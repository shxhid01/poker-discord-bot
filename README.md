# Poker ledger

**[Get started with Docker Compose](GET_STARTED.md)** for setup, configuration, backups and updates.

Run one cash game per Discord server. A manager names a banker, the banker accepts, and players report payments to that banker. Only approved buy-ins add to a player's stake. Discord user IDs keep the history intact across name changes.

**The banker checks that the money actually arrived.** The bot records payments made outside Discord. It cannot move, verify or refund money. Use one currency per server. Amounts use dollars and cents.

## Play using buttons

Type `/how to use` once. A manager can click **Start session** and select a banker. The banker clicks **Accept bank** on the public table card. Pin that message so everyone can find it. The table buttons keep working after a bot restart.

- **Buy in / Rebuy** opens an amount form. Confirm payment privately. Use **Withdraw request** to cancel a pending request.
- **Table status**, **History** and **My P&L** show private results.
- **Pending** opens the banker's review queue. **Cash out** opens a player picker and payout form.
- **Audit** downloads the ledger for the banker or manager. **End session** closes a balanced game.

The slash commands below remain available as shortcuts. Enable **Embed Links** for the bot in the poker channel.

## Play a game

Type `/how to use` in Discord for a private quick-start guide, even before a game opens.

Use the same channel throughout the game. A manager is anyone with Manage Server permission. The banker can be any human member with access to the channel, including the manager.

1. A manager runs `/session start banker:@Alex` in the poker channel. Wait for Alex to accept before sending money.
2. Alex checks `/session status`, verifies any existing funds, and runs `/session accept`.
3. Sam runs `/buyin amount:25`. The private prompt shows the amount and the banker's account. Sam pays Alex directly, then clicks **I've sent it**. Opening the prompt alone creates no entry.
4. Alex gets a DM with Sam's identity, amount and request number. Alex checks the payment and clicks **Approve receipt** or **Reject**. Sam should take chips only after approval.
5. Sam repeats `/buyin amount:10` for a rebuy. Each payment needs separate approval.
6. Alex also wants to play. Alex runs `/buyin amount:25`, puts $25 into the bank, and clicks **Confirm my stake**. The audit marks it self-confirmed.
7. The bank now holds $60. After paying Sam, Alex runs `/cashout amount:42.50 player:@Sam`. Alex records the remaining payout with `/cashout amount:17.50 player:@Alex`. Sam made $7.50 and Alex lost $7.50.
8. Alex runs `/session end`. Each player can run `/pnl` for session results and cumulative profit graphs.

Enter the **full payout**, including returned stake. Use **0** for a bust. A cash-out is final for that table. Use rebuys before cashing out. The bank cannot go negative. Closing requires every request to be resolved, every approved player to cash out and total payouts to equal approved buy-ins. This assumes no rake or fees.

## Managing the bank

Session announcements are public in the poker channel. Amounts, review buttons and reports are private replies or DMs. Never paste payment credentials into the bot.

| Command | Who | What it does |
| --- | --- | --- |
| `/session status` | Everyone at the table | Shows the banker, your latest request, stake and payout. Banker and managers also see pending amounts, balance, player IDs and latest entry numbers. |
| `/buyin amount:25 player:@Sam` | Banker or manager | Reports for Sam. Only the assigned banker can approve, even if a manager submits. |
| `/pending` | Banker | Reviews the oldest pending buy-in. Use `/pending request:3` for a particular one. Works when DMs fail. |
| `/cancel request:3` | Player or submitter | Withdraws a pending request. Settle any real payment separately. |
| `/undo entry:6 player:@Sam` | Banker | Voids the player's latest active entry in the current session. A voided cash-out reopens the stake. Corrected buy-ins need fresh approval. |
| `/session handover banker:@Jo` | Manager | Pauses play, changes the banker and sets the channel where the command is run. |
| `/session end` | Banker or manager | Closes a balanced session or cancels an empty setup. Closed sessions are locked. |
| `/session audit` | Banker or manager | Downloads a private log with assignments, requests, decisions, corrections and player results. Use `/session audit number:1` for a past game. |
| `/history` and `/pnl` | Player | Shows your 15 latest active entries or your profit graphs. Managers can add `player:@Sam`. Open stakes are excluded from profit. |

## Recovering from mistakes

- **Wrong amount** — Cancel or reject a pending request using its request number. After approval use the ledger entry number for `/undo`. Work backwards from that player's latest entry. If undoing a buy-in would overdraw the bank, correct the affected payouts first.
- **Prompt expired or bot restarted** — Check `/session status` first. If no request exists, reopen `/buyin` for the amount already sent. Do not pay twice. The initial prompt lasts ten minutes while the bot is running. Submitted requests and approval buttons survive restarts. Only one request can be pending per player. Repeated clicks cannot credit a request twice.
- **Banker change** — Pause payments and reconcile funds directly. After handover the former banker loses approval access. The replacement checks `/session status` and uses `/session accept`. Pending requests keep their original payee. Verify those transfers before approving with `/pending`.
- **Player left Discord** — Copy the numeric Discord ID from `/session status`. For `/cashout` or `/undo`, use `player_id` instead of `player`.

## Start on Windows

1. Create a dedicated application in the [Discord Developer Portal](https://discord.com/developers/applications). Get its bot token from the Bot tab. Keep the token private.
2. In Installation, configure Guild Install with the bot and applications.commands scopes. Grant View Channels, Send Messages, Embed Links and Attach Files in your poker channel. Use the install link to add the bot to your server.
3. Use Python 3.13. For a fresh checkout, run these commands in PowerShell from the project folder. Skip this block if the virtual environment and .env are already prepared.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
~~~

4. Edit .env and put the token after DISCORD_TOKEN=. Optionally set GUILD_ID to the numeric server ID for single-server command registration. Leave it blank for global registration. Global commands can take time to appear.
5. Run the bot and keep the process running.

~~~powershell
.\.venv\Scripts\python.exe bot.py
~~~

Run one instance. Restart after updates to sync commands. Stop the bot before backing up `poker.sqlite3` and keep backups private. On upgrade, the first session in each server carries in any previously open stakes. The banker should check them before accepting. Completed history stays intact.

## Test without Discord

Run `.\.venv\Scripts\python.exe -m unittest -v`. Tests use temporary or in-memory databases and simulated Discord interactions. To check the real integration, try the example in a private test server with pretend amounts. Check that a non-banker cannot approve and that `/pending` still works with DMs disabled.
