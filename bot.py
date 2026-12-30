import asyncio
import io
import os
from itertools import accumulate
from pathlib import Path
from threading import Lock

import discord
from discord import app_commands as commands
from dotenv import load_dotenv

from banking import (
    GOLD,
    GREEN,
    RED,
    ReviewAction,
    SentPrompt,
    card,
    notify,
    private,
    review,
    status,
    table_link,
    user_errors,
)
from ledger import Ledger, PokerError, money

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
os.environ.setdefault("MPLCONFIGDIR", str(ROOT / ".mpl"))

chart_lock = Lock()


def chart(results):
    from matplotlib.figure import Figure
    from matplotlib.ticker import MaxNLocator

    with chart_lock:
        bg, ink, green, red = "#101827", "#dce6f4", "#44dfb1", "#ff7889"
        fig = Figure(figsize=(9, 5), facecolor=bg, layout="constrained")
        line, bars = fig.subplots(2, sharex=True)
        values = [v / 100 for v in results]
        x = range(1, len(values) + 1)
        line.plot(
            range(len(values) + 1),
            list(accumulate(values, initial=0)),
            color="#82b6ff",
            linewidth=2.5,
            marker="o" if len(values) < 40 else None,
        )
        bars.bar(x, values, color=[green if v >= 0 else red for v in values])
        bars.set_xlabel("Completed session", color=ink)
        bars.xaxis.set_major_locator(MaxNLocator(integer=True))
        for ax, title in zip((line, bars), ("Running P&L ($)", "Session P&L ($)"), strict=True):
            ax.set_facecolor(bg)
            ax.set_title(title, loc="left", color=ink, weight="bold")
            ax.spines[:].set_visible(False)
            ax.tick_params(colors=ink, length=0, pad=7)
            ax.axhline(0, color=ink, alpha=0.4, linewidth=1)
            ax.grid(axis="y", color=ink, alpha=0.09)
            ax.set_axisbelow(True)
            ax.set_xlim(-0.2, len(values) + 0.7)
        output = io.BytesIO()
        fig.savefig(output, format="png", dpi=125)
        output.seek(0)
        return output


class Poker(discord.Client):
    async def close(self):
        await super().close()
        if hasattr(self, "ledger"):
            self.ledger.db.close()

    async def setup_hook(self):
        data_dir = Path(os.getenv("POKER_DATA_DIR") or ROOT)
        self.ledger = Ledger(data_dir / "poker.sqlite3")
        self.add_dynamic_items(ReviewAction, TableAction)
        if guild_id := os.getenv("GUILD_ID"):
            guild = discord.Object(id=int(guild_id))
            tree.copy_global_to(guild=guild)
            await tree.sync(guild=guild)
        else:
            await tree.sync()

    async def on_ready(self):
        print(f"Poker bot connected as {self.user} in {len(self.guilds)} server(s).", flush=True)


client = Poker(intents=discord.Intents.default(), allowed_mentions=discord.AllowedMentions.none())
tree = commands.CommandTree(client)


sessions = commands.Group(name="session", description="Run a poker table", guild_only=True)
tree.add_command(sessions)

how = commands.Group(name="how", description="Poker bot help", guild_only=True)
to = commands.Group(name="to", description="Getting started", parent=how)
tree.add_command(how)


@to.command(name="use", description="Show a private guide for players, bankers and managers")
async def how_to_use(i: discord.Interaction):
    await private(
        i,
        "**01   ·   Open a table**\n"
        "A server manager clicks **Start session** below and selects a banker. The banker checks "
        "**Table status** and clicks **Accept bank**. Wait for acceptance before paying.\n\n"
        "**02   ·   Get chips**\n"
        "Select **Buy in / Rebuy**, enter your amount and check the banker. Pay them directly, "
        "then click **I've sent it**. Take chips only after approval. The bot never moves money.\n\n"
        "**03   ·   Run the bank**\n"
        "Review DMs or click **Pending**. Verify the funds before approving. "
        "To play too, choose **Buy in / Rebuy** and **Confirm my stake**.\n\n"
        "**04   ·   Settle up**\n"
        "After paying someone, the banker clicks **Cash out**, selects the player and enters the full "
        "payout, including their stake. Use 0 for a bust. When everyone is paid and the balance is zero, "
        "click **End session**. View your results with **My P&L**.\n\n"
        "**Shortcuts**\n`/session start` · `/buyin` · `/pending` · `/cashout` · `/pnl`\n"
        "For corrections use `/cancel` on a pending request or ask the banker to use `/undo`.",
        title="♠  How to play",
        view=HelpMenu(),
    )


def manager(i):
    return i.permissions.manage_guild


def current(i):
    table = i.client.ledger.session(i.guild_id)
    if i.channel_id != table.channel:
        raise PokerError(f"Use the poker channel <#{table.channel}>.")
    return table


def human(player):
    if player.bot:
        raise PokerError("Choose a human member.")


def text_file(body, filename):
    return discord.File(io.BytesIO(body.encode()), filename=filename)


async def assign(i, banker, *, handover):
    if not manager(i):
        raise PokerError("Requires Manage Server.")
    human(banker)
    if not i.channel.permissions_for(banker).view_channel:
        raise PokerError("The banker needs access to this channel.")
    db = i.client.ledger
    if handover:
        previous = db.session(i.guild_id)
        table = db.handover(i.guild_id, previous.id, i.user.id, banker.id, i.channel_id)
        intro = f"Session #{table.id} paused for handover from <@{previous.banker}>."
    else:
        table = db.start(i.guild_id, i.channel_id, i.user.id, banker.id)
        intro = f"Poker session #{table.id} created."
    embed = card(
        intro,
        f"Banker  ·  {banker.mention}\n\nCheck the table balance and verify any existing funds, then click **Accept bank**. Wait for acceptance before paying.",
        GOLD,
    )
    await i.response.send_message(
        banker.mention,
        embed=embed,
        view=panel(table, "waiting"),
        allowed_mentions=discord.AllowedMentions(users=[banker]),
    )


@sessions.command(name="start", description="Manager · Set up a new poker session with a designated banker")
@user_errors
async def start(i: discord.Interaction, banker: discord.Member):
    await assign(i, banker, handover=False)


@sessions.command(
    name="handover", description="Manager · Pause and assign a replacement banker in this channel"
)
@user_errors
async def handover(i: discord.Interaction, banker: discord.Member):
    await assign(i, banker, handover=True)


@sessions.command(name="accept", description="Banker · Accept responsibility for the bank and open play")
@user_errors
async def accept(i: discord.Interaction):
    t = current(i)
    i.client.ledger.accept(t.guild, t.id, i.user.id)
    embed = card(f"♠  Session #{t.id} is open", f"Banker  ·  <@{t.banker}>", GREEN)
    embed.add_field(
        name="Players",
        value="Choose **Buy in / Rebuy**. Pay the banker directly and confirm you sent it. Wait for approval before taking chips.",
        inline=False,
    )
    embed.add_field(
        name="Banker",
        value="Check **Pending** to verify receipts. Record each payout with **Cash out**.",
        inline=False,
    )
    await publish(i, embed, panel(t, "open"))


@sessions.command(
    name="status", description="Check the banker and your stake. Banker and managers see the full table."
)
@user_errors
async def session_status(i: discord.Interaction):
    t = current(i)
    text = status(i.client.ledger, t, i.user.id, manager(i))
    if len(text) > 3900:
        await private(i, f"Session #{t.id} · Full standings attached.", file=text_file(text, "table.txt"))
    else:
        await private(i, text, title="Table status", color=GREEN if t.accepted else GOLD)


@sessions.command(
    name="audit", description="Banker or manager · Download the private transaction log for a session"
)
@user_errors
async def audit(i: discord.Interaction, number: commands.Range[int, 1] | None = None):
    db = i.client.ledger
    t = db.session(i.guild_id, number)
    text = db.audit(t.guild, t.id, i.user.id, manager=manager(i))
    await private(
        i, f"Session #{t.id} · Keep this file private.", file=text_file(text, f"session-{t.id}.txt")
    )


@sessions.command(name="end", description="Banker or manager · Close a balanced session after all payouts")
@user_errors
async def end(i: discord.Interaction):
    t = current(i)
    i.client.ledger.end(t.guild, t.id, i.user.id, manager=manager(i))
    await i.response.send_message(f"**Session #{t.id} closed** · Bank balanced. Use /pnl for your results.")


@tree.command(description="Start your buy-in or rebuy. The banker must confirm receipt before it counts.")
@commands.guild_only()
@commands.describe(
    amount="Dollars, e.g. 25 or 25.50", player="Banker and managers only · Report for another player"
)
@user_errors
async def buyin(i: discord.Interaction, amount: str, player: discord.Member | None = None):
    player = player or i.user
    human(player)
    t = current(i)
    db = i.client.ledger
    if i.user.id == t.banker:
        item = db.submit(t.guild, t.id, i.user.id, player.id, amount)
        text, view = review(t, item)
        await private(i, text, view=view, title="Confirm payment", color=GOLD)
        return
    cents = db.check_buyin(t.guild, t.id, i.user.id, player.id, amount, manager=manager(i))
    await private(
        i,
        f"**Session #{t.id} · Buy-in {money(cents)} for {player.mention}**\n"
        f"Pay <@{t.banker}> directly using your agreed method. This bot does not move money.\n"
        "Click only after payment. If already paid, do not pay again. This prompt expires in 10 minutes.",
        view=SentPrompt(t, i.user.id, player, amount),
        title="Buy-in instructions",
        color=GOLD,
    )


@tree.command(description="Banker · Review the oldest pending buy-in or select a request by number")
@commands.guild_only()
@user_errors
async def pending(i: discord.Interaction, request: commands.Range[int, 1] | None = None):
    t = current(i)
    if i.user.id != t.banker:
        raise PokerError("Only the banker can review requests.")
    if not t.accepted:
        raise PokerError("Check /session status, then use /session accept first.")
    queue = i.client.ledger.requests(t.id)
    if not queue:
        return await private(i, "No pending requests.")
    item = next((r for r in queue if request is None or r.id == request), None)
    if not item:
        raise PokerError("That request is not pending. Check /session status.")
    text, view = review(t, item)
    await private(i, text, title=f"Banker inbox  ·  {len(queue)} pending", color=GOLD, view=view)


@tree.command(description="Withdraw a pending request by number. This does not refund a payment.")
@commands.guild_only()
@user_errors
async def cancel(i: discord.Interaction, request: commands.Range[int, 1]):
    t = current(i)
    item, _ = i.client.ledger.decide(t.guild, t.id, i.user.id, request, "cancelled")
    await private(i, f"Cancelled request #{item.id}. Resolve any real payment directly with the banker.")


def settlement_player(i, table, player, player_id):
    if i.user.id != table.banker:
        raise PokerError("Only the assigned banker can do that.")
    if player is not None and player_id is None:
        human(player)
        return player.id
    # The member picker cannot select a player who left the server mid-session.
    if (
        player is None
        and player_id
        and len(player_id) <= 20
        and player_id.isascii()
        and player_id.isdecimal()
        and int(player_id) in i.client.ledger.seats(table.id)
    ):
        return int(player_id)
    raise PokerError("Choose a player or copy one player_id from /session status.")


@tree.command(description="Banker · Record the full payout after paying a player. Use 0 for a bust.")
@commands.guild_only()
@commands.describe(
    player="Player receiving the payout", player_id="If they left the server, use their ID instead"
)
@user_errors
async def cashout(
    i: discord.Interaction, amount: str, player: discord.Member | None = None, player_id: str | None = None
):
    t = current(i)
    uid = settlement_player(i, t, player, player_id)
    result = i.client.ledger.cashout(t.guild, t.id, i.user.id, uid, amount)
    await private(
        i,
        f"<@{uid}> · {result}\nBank remaining  ·  **{money(i.client.ledger.balance(t.id))}**",
        title="Payout recorded",
        color=GREEN,
    )
    if uid != t.banker:
        await notify(
            i.client, uid, f"Session #{t.id} · {result}\nCheck /history and /pnl.\n{table_link(t)}"
        )


@tree.command(description="Banker · Void the latest active entry for a player in the current session")
@commands.guild_only()
@commands.describe(player="Player to correct", player_id="If they left the server, use their ID instead")
@user_errors
async def undo(
    i: discord.Interaction,
    entry: commands.Range[int, 1],
    player: discord.Member | None = None,
    player_id: str | None = None,
):
    t = current(i)
    uid = settlement_player(i, t, player, player_id)
    text = i.client.ledger.undo(t.guild, t.id, i.user.id, uid, entry)
    await private(i, f"<@{uid}> · {text}")
    if uid != t.banker:
        await notify(
            i.client,
            uid,
            f"Session #{t.id} · Banker voided your entry #{entry}. Check /history.\n{table_link(t)}",
        )


@tree.command(description="View the last 15 active entries. Managers can select another player.")
@commands.guild_only()
@user_errors
async def history(i: discord.Interaction, player: discord.Member | None = None):
    player = player or i.user
    if player.id != i.user.id and not manager(i):
        raise PokerError("You can view your own history.")
    rows = i.client.ledger.history(i.guild_id, player.id)
    lines = [
        f"#{num} · {stamp} UTC · {kind} {money(amount)}" for num, kind, amount, stamp in rows[-15:][::-1]
    ]
    await private(
        i, player.mention + "\n" + ("\n".join(lines) or "No entries."), title="Recent transactions"
    )


@tree.command(description="View your P&L graphs. Managers can select another player.")
@commands.guild_only()
@user_errors
async def pnl(i: discord.Interaction, player: discord.Member | None = None):
    player = player or i.user
    if player.id != i.user.id and not manager(i):
        raise PokerError("You can view your own P&L.")
    results, stake = i.client.ledger.report(i.guild_id, player.id)
    summary = (
        f"{player.mention} · **Net {money(sum(results))}** · {len(results)} closed sessions"
        f"\nOpen buy-ins excluded · {money(stake)}"
    )
    if not results:
        return await private(i, summary + "\nGraphs appear after the first cash-out.")
    await i.response.defer(ephemeral=True, thinking=True)
    png = await asyncio.to_thread(chart, results)
    await private(
        i,
        summary,
        title="Profit & loss",
        color=GREEN if sum(results) >= 0 else RED,
        file=discord.File(png, filename="pnl.png"),
    )


async def publish(i, embed, view):
    if i.type == discord.InteractionType.component:
        await i.response.edit_message(content=None, embed=embed, view=view)
    else:
        await i.response.send_message(embed=embed, view=view)


def check_table(i, number, banker):
    t = current(i)
    if t.id != number or t.banker != banker:
        raise PokerError("This table has changed. Use the most recent table message.")
    return t


class PaymentForm(discord.ui.Modal):
    def __init__(self, table, payout):
        super().__init__(title="Record full payout" if payout else "Buy in or rebuy", timeout=300)
        self.table = table
        self.player = None
        if payout:
            self.player = discord.ui.UserSelect(placeholder="Choose the player you paid", required=True)
            self.add_item(discord.ui.Label(text="Player", component=self.player))
        self.amount = discord.ui.TextInput(placeholder="25.00", max_length=12)
        self.add_item(
            discord.ui.Label(
                text="Amount in dollars",
                component=self.amount,
                description="Include returned stake. Enter 0 for a bust."
                if payout
                else "Check the banker on the next screen before paying.",
            )
        )

    @user_errors
    async def on_submit(self, i):
        check_table(i, self.table.id, self.table.banker)
        if self.player is None:
            await buyin.callback(i, self.amount.value)
        else:
            if not self.player.values:
                raise PokerError("Select the player you paid.")
            await cashout.callback(i, self.amount.value, self.player.values[0])


class HelpMenu(discord.ui.View):
    @discord.ui.button(label="Start session", style=discord.ButtonStyle.success)
    @user_errors
    async def setup(self, i, button):
        if not manager(i):
            raise PokerError("A server manager must start the table.")
        await private(i, "Choose a banker for this channel.", view=ChooseBanker())

    @discord.ui.button(label="Table status")
    async def info(self, i, button):
        await session_status.callback(i)

    @discord.ui.button(label="My P&L")
    async def results(self, i, button):
        await pnl.callback(i)


class ChooseBanker(discord.ui.View):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Select banker")
    @user_errors
    async def choose(self, i, select):
        banker = select.values[0]
        if not isinstance(banker, discord.Member):
            raise PokerError("Choose a server member.")
        await start.callback(i, banker)


def panel(table, state):
    view = discord.ui.View(timeout=None)

    def add(key, label, row=0, style=discord.ButtonStyle.secondary):
        button = discord.ui.Button(
            label=label, row=row, style=style, custom_id=f"table:{table.id}:{table.banker}:{key}"
        )
        view.add_item(TableAction(button, row=row))

    if state == "waiting":
        add("accept", "Accept bank", style=discord.ButtonStyle.success)
    if state == "open":
        add("buy", "Buy in / Rebuy", style=discord.ButtonStyle.success)
    if state != "closed":
        add("status", "Table status", style=discord.ButtonStyle.primary)
    add("pnl", "My P&L")
    add("history", "History")
    add("help", "How to play")
    if state == "open":
        add("pending", "Pending", 1)
        add("pay", "Cash out", 1)
        add("audit", "Audit", 1)
    if state != "closed":
        add("end", "End session", 1, discord.ButtonStyle.danger)
    return view


class TableAction(discord.ui.DynamicItem[discord.ui.Button], template=r"table:([0-9]+):([0-9]+):([a-z]+)"):
    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item)

    @user_errors
    async def callback(self, i):
        _, number, banker, action = self.custom_id.split(":")
        reports = {"pnl": pnl, "history": history, "help": how_to_use}
        if action in reports:
            return await reports[action].callback(i)
        table = check_table(i, int(number), int(banker))
        if action in ("buy", "pay"):
            if not table.accepted:
                raise PokerError("Wait for the banker to accept.")
            if action == "pay" and i.user.id != table.banker:
                raise PokerError("Only the banker can record payouts.")
            return await i.response.send_modal(PaymentForm(table, action == "pay"))
        commands_by_action = {
            "accept": accept,
            "status": session_status,
            "pending": pending,
            "audit": audit,
            "end": end,
        }
        await commands_by_action[action].callback(i)


if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set DISCORD_TOKEN in .env first.")
    client.run(token)
