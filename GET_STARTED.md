# Get started with Docker Compose

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and start it in Linux container mode, or use Docker Engine with the Compose plugin on Linux. You don't need Python on the host. Open PowerShell in the folder containing `compose.yml`.

## Play using buttons

Type `/how to use` once. A manager can click **Start session** and select a banker. The banker clicks **Accept bank** on the public table card. Pin that message so everyone can find it. The table buttons keep working after a bot restart.

- **Buy in / Rebuy** opens an amount form. Confirm payment privately. Use **Withdraw request** to cancel a pending request.
- **Table status**, **History** and **My P&L** show private results.
- **Pending** opens the banker's review queue. **Cash out** opens a player picker and payout form.
- **Audit** downloads the ledger for the banker or manager. **End session** closes a balanced game.

The slash commands below remain available as shortcuts. Enable **Embed Links** for the bot in the poker channel.

## 1. Invite the bot

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications).
2. On the **Bot** page, generate and copy the bot token. Keep it private.
3. Under **Installation**, configure **Guild Install** with the `bot` and `applications.commands` scopes. Grant **View Channels**, **Send Messages**, **Embed Links** and **Attach Files**. Use the install link to invite the bot.
4. Make sure the banker and players can view the poker channel and use application commands there.

## 2. Configure the environment

Run these commands in PowerShell. They preserve any existing `.env`.

```powershell
docker compose version
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Save these two lines with your own values. On Linux, use `cp -n .env.example .env` and your preferred editor.

```dotenv
DISCORD_TOKEN=replace_with_your_bot_token
GUILD_ID=123456789012345678
```

- **DISCORD_TOKEN** is required. Use the raw bot token without a `Bot` prefix. Never commit it, paste it into chat or put it directly in the YAML.
- **GUILD_ID** is optional. For one server, enable Developer Mode in Discord's advanced settings, right-click your server and select **Copy Server ID**. Leave the value empty for global command registration.

Compose reads `.env` automatically. The build excludes secrets and local databases. The container runs as a non-root user, stores SQLite in the `poker-data` volume at `/data/poker.sqlite3`, and restarts automatically unless stopped. No inbound ports are required.

## 3. Start the bot

**Already have a local poker.sqlite3?** Follow the import instructions below before starting. Run only one copy of the bot.

```powershell
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs -f --tail 50 poker-bot
```

Look for **Poker bot connected as** and the server count. Press Ctrl+C to leave the logs. The bot keeps running while Docker and the host are running.

## 4. Try a game

Run `/how to use` in Discord to see the private guide for players, bankers and managers.

Use pretend amounts in a test server first.

1. A member with **Manage Server** runs `/session start banker:@Alex`. Alex runs `/session accept`.
2. Sam runs `/buyin amount:25`, checks the banker and clicks **I've sent it** after payment.
3. Alex verifies receipt and clicks **Approve receipt** in the DM or uses `/pending`. The bot only records transfers.
4. Alex can also run `/buyin amount:25` and click **Confirm my stake**. Check `/session status` for a $50 bank.
5. Alex records `/cashout amount:30 player:@Sam` and `/cashout amount:20 player:@Alex`, then runs `/session end`. Each player can check `/pnl`.

See the [full command guide](README.md) for rebuys, corrections, banker handover and audit logs.

## Updates and backups

| Task | Command |
| --- | --- |
| Apply code or Dockerfile changes | `docker compose up -d --build` |
| Apply a new token or server ID after editing .env | `docker compose up -d --force-recreate` |
| Stop without removing the container | `docker compose stop` |
| Resume a stopped container | `docker compose start` |
| Remove the container and keep the database | `docker compose down` |

**Avoid `docker compose down -v`. It deletes the volume containing your poker history.** Keep the same Compose project name when upgrading, since changing the project name creates a separate volume.

For a consistent backup, stop the bot before copying the database. Pick a fresh filename for each backup and store it privately.

```powershell
docker compose stop poker-bot
docker compose cp poker-bot:/data/poker.sqlite3 ./poker-backup.sqlite3
docker compose start poker-bot
```

### Import a local ledger into an empty volume

Stop the old bot first. Place a copy of the closed database named `poker.sqlite3` beside `compose.yml`. These PowerShell commands check that the source exists and refuse to replace an existing ledger.

```powershell
if (-not (Test-Path -PathType Leaf ./poker.sqlite3)) { throw "Missing poker.sqlite3" }
docker compose build poker-bot
docker compose run --rm -v "${PWD}/poker.sqlite3:/import.sqlite3:ro" poker-bot python -c "import shutil; shutil.copyfileobj(open('/import.sqlite3','rb'),open('/data/poker.sqlite3','xb'))"
```

If the import succeeds, start the bot as in step 3. Verify `/history` and keep the original backup.

## Troubleshooting

- **Docker command missing** — Install Docker Desktop, start it and open a new terminal.
- **Missing or invalid token** — Check the filename is `.env`, not `.env.txt`. Replace the token if necessary and recreate the container. Use `docker compose config --quiet` for validation because plain `config` can print secrets.
- **No slash commands** — Check the server ID, invite scopes, channel permissions and bot logs. Global registration can take time.
- **DM blocked** — The banker can use `/pending` in the poker channel. Players can check `/session status` without resending money.
