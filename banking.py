"""Private Discord payment prompts and banker receipts."""

import logging
from functools import wraps

import discord

from ledger import PokerError, money

GREEN = 0x25B789
GOLD = 0xEAB54E
RED = 0xE06370
BLUE = 0x598BEA


def card(title, text, color=BLUE):
    embed = discord.Embed(title=title, description=text, color=color)
    return embed.set_footer(text="♠  Poker ledger   •   ♥  ♦  ♣")


async def private(i, text, *, title="♠  Poker table", color=BLUE, **kwargs):
    send = i.followup.send if i.response.is_done() else i.response.send_message
    embed = card(title, text, color)
    if kwargs.get("file") and kwargs["file"].filename == "pnl.png":
        embed.set_image(url="attachment://pnl.png")
    await send(embed=embed, ephemeral=True, **kwargs)


def user_errors(callback):
    """Keep expected validation errors private, including on public commands."""

    @wraps(callback)
    async def wrapped(*args, **kwargs):
        try:
            return await callback(*args, **kwargs)
        except PokerError as error:
            i = next(arg for arg in args if isinstance(arg, discord.Interaction))
            await private(i, str(error), title="Action unavailable", color=RED)

    return wrapped


async def notify(client, user_id, body, **kwargs):
    # Delivery is best effort. The database, not a DM, is the source of truth.
    try:
        channel = await client.create_dm(discord.Object(id=user_id))
        await channel.send(
            embed=card(
                "Payment review" if "view" in kwargs else "Table update",
                body,
                GOLD if "view" in kwargs else BLUE,
            ),
            **kwargs,
        )
        return True
    except (discord.HTTPException, OSError):
        logging.getLogger(__name__).info("Could not deliver poker notification to %s", user_id)
        return False


def table_link(table):
    return f"https://discord.com/channels/{table.guild}/{table.channel}"


def display_name(name):
    # Keep user-controlled names separate from mentions and payment instructions.
    return "`" + " ".join(name.split()).replace("`", "'") + "`"


def review(table, item, *, server=None, player_name=None):
    own = item.player == table.banker
    lines = [
        f"**Session #{table.id} · Buy-in #{item.id} · {money(item.cents)}**",
        f"Player <@{item.player}> · ID `{item.player}`",
        f"{item.created} UTC",
    ]
    if server:
        lines.append(f"Server · {display_name(server)}")
    if player_name:
        lines.append(f"Player name · {display_name(player_name)}")
    if item.submitted_by != item.player:
        lines.append(f"Reported by <@{item.submitted_by}>")
    if item.banker != table.banker:
        lines.append(f"Originally payable to <@{item.banker}>. Verify the handover first.")
    if own:
        lines.append(
            "Confirm only after putting your own stake in the bank. This is logged as self-confirmed."
        )
    else:
        lines.append("Check the actual funds before approving. Release chips only once.")
    view = discord.ui.View(timeout=None)
    for state, label, style in (
        ("approved", "Confirm my stake" if own else "Approve receipt", discord.ButtonStyle.success),
        ("rejected", "Reject", discord.ButtonStyle.danger),
    ):
        button = discord.ui.Button(
            label=label, style=style, custom_id=f"poker:{state}:{table.guild}:{table.id}:{item.id}"
        )
        view.add_item(ReviewAction(button))
    return "\n".join(lines), view


class ReviewAction(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"poker:(approved|rejected):([0-9]+):([0-9]+):([0-9]+)",
):
    """Rehydrate from the button ID after a restart. Recheck authority on every click."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item)

    @user_errors
    async def callback(self, i):
        _, decision, guild, session, request = self.custom_id.split(":")
        guild, session, request = int(guild), int(session), int(request)
        db = i.client.ledger
        if i.guild_id is not None and i.guild_id != guild:
            raise PokerError("Wrong server.")
        table = db.session(guild)
        if table.id != session or table.banker != i.user.id:
            raise PokerError("This is not your active banker assignment.")
        if i.guild_id is None:
            # A forwarded or old DM must not grant access after leaving the server.
            await i.response.defer()
            server = i.client.get_guild(guild)
            if server is None:
                raise PokerError("Could not verify server membership. Use /pending in the server.")
            try:
                member = await server.fetch_member(i.user.id)
            except (discord.HTTPException, OSError):
                raise PokerError(
                    "Could not verify server membership. Use /pending in the server."
                ) from None
            channel = server.get_channel_or_thread(table.channel)
            if not channel or not channel.permissions_for(member).view_channel:
                raise PokerError("Could not verify table access. Use /pending in the server.")
        item, entry = db.decide(guild, session, i.user.id, request, decision)
        result = (
            f"Session #{session} · Request #{request} **{decision}** · "
            f"<@{item.player}> · {money(item.cents)}"
        )
        if entry:
            result += f"\nEntry #{entry} · Approved stake {money(db.seats(session)[item.player].stake)}"
        else:
            result += "\nNo chips credited. Check with the banker before sending anything again."
        receipt = card("Payment approved" if entry else "Payment rejected", result, GREEN if entry else RED)
        if i.response.is_done():
            await i.edit_original_response(embed=receipt, view=None)
        else:
            await i.response.edit_message(embed=receipt, view=None)
        if item.player != i.user.id:
            delivered = await notify(i.client, item.player, f"{result}\n{table_link(table)}")
            if not delivered:
                await private(i, "Decision saved. Player DMs unavailable. They can check /session status.")


class CancelRequest(discord.ui.View):
    def __init__(self, item):
        super().__init__(timeout=600)
        self.item = item

    @discord.ui.button(label="Withdraw request", style=discord.ButtonStyle.danger)
    @user_errors
    async def withdraw(self, i, button):
        i.client.ledger.decide(i.guild_id, self.item.session, i.user.id, self.item.id, "cancelled")
        await i.response.edit_message(
            embed=card(
                "Request withdrawn", "No chips credited. Arrange any refund directly with the banker.", GOLD
            ),
            view=None,
        )


class SentPrompt(discord.ui.View):
    """A short-lived payment instruction. Only the sent declaration creates a request."""

    def __init__(self, table, submitter, player, amount):
        super().__init__(timeout=600)
        self.table = table
        self.submitter = submitter
        self.player = player.id
        self.player_name = player.display_name
        self.amount = amount
        if submitter != self.player:
            self.sent.label = "Player has sent it"

    @discord.ui.button(label="I've sent it", style=discord.ButtonStyle.primary)
    @user_errors
    async def sent(self, i, button):
        t = self.table
        if i.user.id != self.submitter or i.guild_id != t.guild or i.channel_id != t.channel:
            raise PokerError("This payment prompt belongs to another player or table.")
        if self.is_finished():
            raise PokerError("This prompt has expired. Check /session status.")
        item = i.client.ledger.submit(
            t.guild,
            t.id,
            self.submitter,
            self.player,
            self.amount,
            manager=i.permissions.manage_guild,
            payee=t.banker,
        )
        self.stop()
        await i.response.edit_message(
            embed=card(
                "Awaiting banker",
                f"**Pending #{item.id}** · {money(item.cents)} for <@{item.player}>"
                f"\nWait for <@{t.banker}> to confirm receipt. Check /session status or /cancel request:{item.id}.",
                GOLD,
            ),
            view=CancelRequest(item),
        )
        text, view = review(t, item, server=i.guild.name, player_name=self.player_name)
        if not await notify(i.client, t.banker, f"{text}\n{table_link(t)}", view=view):
            await private(
                i,
                f"Banker DMs unavailable. Ask <@{t.banker}> to use /pending request:{item.id}. "
                "Your request is saved. Do not resend money.",
            )


def status(db, table, user, manager):
    number = table.id
    seats = db.seats(number)
    lines = [f"**Session #{number}** · <#{table.channel}> · Banker <@{table.banker}>"]
    if not table.accepted:
        lines.append("**Paused.** Do not send money. Banker must click **Accept bank**.")
    else:
        lines.append("Choose **Buy in / Rebuy** at the table. Verify the banker before paying.")
    if user in seats:
        seat = seats[user]
        lines.append(f"Your approved stake · {money(seat.stake)}")
        if seat.payout is not None:
            lines.append(f"Paid {money(seat.payout)} · P&L {money(seat.payout - seat.stake)}")
    mine = db.requests(number, pending=False, player=user)
    if mine:
        req = mine[-1]
        lines.append(f"Your latest request #{req.id} · {money(req.cents)} · {req.state}")
        if req.state == "pending":
            lines.append(f"Waiting for confirmation. To withdraw the request use /cancel request:{req.id}.")
    if manager or user == table.banker:
        pending = db.requests(number)
        total = sum(s.stake for s in seats.values())
        paid = sum(s.payout or 0 for s in seats.values())
        lines += [
            "",
            f"**Bank {money(total - paid)}** · In {money(total)} · Paid {money(paid)}",
            f"{len(pending)} pending · {money(sum(r.cents for r in pending))} excluded · Review with **Pending**",
        ]
        lines.extend(f"Request #{r.id} · <@{r.player}> · {money(r.cents)}" for r in pending)
        for seat in seats.values():
            payout = "playing" if seat.payout is None else f"paid {money(seat.payout)}"
            lines.append(
                f"<@{seat.player}> (`{seat.player}`) · {money(seat.stake)} in · {payout} · Entry #{seat.last_entry}"
            )
        if seats and not pending and all(s.payout is not None for s in seats.values()):
            if paid == total:
                lines.append("All payouts recorded. Click **End session** to close the table.")
            else:
                lines.append("Money remains in the bank. Use /undo to correct a payout before closing.")
    return "\n".join(lines)
