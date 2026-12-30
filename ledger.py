"""Server-scoped poker ledger. All monetary values in SQLite are integer cents."""

import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, replace


class PokerError(ValueError):
    """An expected rule or input error safe to explain to a Discord user."""


def parse_amount(value, cashout=False):
    value = value.strip()
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
        raise PokerError("Enter an amount like 25 or 25.50 with up to nine whole digits.")
    whole, _, fraction = value.partition(".")
    cents = int(whole) * 100 + int(fraction.ljust(2, "0"))
    if not cents and not cashout:
        raise PokerError("Buy-ins must be positive.")
    return cents


def money(cents):
    return f"{'-' if cents < 0 else ''}${abs(cents) // 100:,}.{abs(cents) % 100:02}"


@dataclass(frozen=True)
class Session:
    id: int
    guild: int
    channel: int
    banker: int
    accepted: str | None
    ended: str | None


@dataclass(frozen=True)
class Request:
    id: int
    session: int
    player: int
    submitted_by: int
    banker: int
    cents: int
    state: str
    created: str


@dataclass(frozen=True)
class Seat:
    player: int
    stake: int
    payout: int | None
    last_entry: int


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(
                id INTEGER PRIMARY KEY, guild INTEGER NOT NULL, channel INTEGER NOT NULL,
                banker INTEGER NOT NULL, accepted TEXT, ended TEXT, ended_by INTEGER);
            CREATE UNIQUE INDEX IF NOT EXISTS live_table ON sessions(guild) WHERE ended IS NULL;
            CREATE TABLE IF NOT EXISTS assignments(
                id INTEGER PRIMARY KEY, session INTEGER NOT NULL REFERENCES sessions,
                banker INTEGER NOT NULL, assigned_by INTEGER NOT NULL,
                created TEXT DEFAULT CURRENT_TIMESTAMP, accepted TEXT);
            CREATE TABLE IF NOT EXISTS requests(
                id INTEGER PRIMARY KEY, session INTEGER NOT NULL REFERENCES sessions,
                player INTEGER NOT NULL, submitted_by INTEGER NOT NULL, banker INTEGER NOT NULL,
                cents INTEGER NOT NULL CHECK(cents>0), created TEXT DEFAULT CURRENT_TIMESTAMP,
                state TEXT NOT NULL DEFAULT 'pending'
                    CHECK(state IN ('pending','approved','rejected','cancelled')),
                decided_by INTEGER, decided TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS one_pending ON requests(session,player)
                WHERE state='pending';
            CREATE INDEX IF NOT EXISTS queue ON requests(session,id);
            CREATE TABLE IF NOT EXISTS entries(
                id INTEGER PRIMARY KEY, guild INTEGER, player INTEGER, actor INTEGER,
                kind TEXT, cents INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP,
                void_by INTEGER, void_at TEXT);
            CREATE INDEX IF NOT EXISTS history ON entries(guild, player, id);
        """)
        # Upgrade the original ledger without rewriting player history or entry IDs.
        with self._write():
            columns = {r[1] for r in self.db.execute("PRAGMA table_info(entries)")}
            if "session" not in columns:
                self.db.execute("ALTER TABLE entries ADD COLUMN session INTEGER REFERENCES sessions")
            if "request" not in columns:
                self.db.execute("ALTER TABLE entries ADD COLUMN request INTEGER REFERENCES requests")
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS credit ON entries(request)")
            self.db.execute("CREATE INDEX IF NOT EXISTS roster ON entries(session, player)")

    @contextmanager
    def _write(self):
        # Validate and mutate under one lock, even across separate bot connections.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def session(self, guild, number=None):
        clause = "ended IS NULL" if number is None else "id=?"
        params = (guild,) if number is None else (guild, number)
        row = self.db.execute(
            f"""SELECT id,guild,channel,banker,accepted,ended
            FROM sessions WHERE guild=? AND {clause}""",
            params,
        ).fetchone()
        if not row:
            if number is not None:
                raise PokerError("Session not found in this server.")
            raise PokerError("No active session. A server manager can use /session start.")
        return Session(*row)

    def _active(self, guild, number, banker=None, *, ready=True):
        table = self.session(guild)
        if table.id != number:
            raise PokerError("That session has ended. Check /session status.")
        if banker is not None and banker != table.banker:
            raise PokerError("Only the assigned banker can do that.")
        if ready and not table.accepted:
            raise PokerError("Wait for the banker to accept with /session accept before sending money.")
        return table

    def start(self, guild, channel, actor, banker):
        with self._write():
            if self.db.execute(
                "SELECT 1 FROM sessions WHERE guild=? AND ended IS NULL", (guild,)
            ).fetchone():
                raise PokerError("This server already has a session. Use /session status.")
            number = self.db.execute(
                "INSERT INTO sessions(guild,channel,banker) VALUES(?,?,?)", (guild, channel, banker)
            ).lastrowid
            self.db.execute(
                "INSERT INTO assignments(session,banker,assigned_by) VALUES(?,?,?)", (number, banker, actor)
            )
            # Only unfinished legacy stakes carry into the first table.
            self.db.execute(
                """UPDATE entries AS e SET session=? WHERE guild=? AND session IS NULL
                AND void_by IS NULL AND kind='buyin' AND NOT EXISTS (
                    SELECT 1 FROM entries c WHERE c.guild=e.guild AND c.player=e.player
                    AND c.kind='cashout' AND c.void_by IS NULL AND c.id>e.id)""",
                (number, guild),
            )
            return self.session(guild)

    def handover(self, guild, number, actor, banker, channel):
        with self._write():
            table = self._active(guild, number, ready=False)
            if table.banker == banker and table.channel == channel:
                raise PokerError("This banker and channel are already assigned.")
            self.db.execute(
                "UPDATE sessions SET banker=?, channel=?, accepted=NULL WHERE id=?",
                (banker, channel, number),
            )
            self.db.execute(
                "INSERT INTO assignments(session,banker,assigned_by) VALUES(?,?,?)", (number, banker, actor)
            )
            return self.session(guild)

    def accept(self, guild, number, actor):
        with self._write():
            table = self._active(guild, number, actor, ready=False)
            if table.accepted:
                raise PokerError("Banker already confirmed.")
            self.db.execute("UPDATE sessions SET accepted=CURRENT_TIMESTAMP WHERE id=?", (number,))
            self.db.execute(
                """UPDATE assignments SET accepted=CURRENT_TIMESTAMP
                WHERE id=(SELECT MAX(id) FROM assignments WHERE session=?)""",
                (number,),
            )
            return self.session(guild)

    def seats(self, number):
        rows = self.db.execute(
            """SELECT player, SUM(CASE WHEN kind='buyin' THEN cents ELSE 0 END),
                MAX(CASE WHEN kind='cashout' THEN cents END), MAX(id)
            FROM entries WHERE session=? AND void_by IS NULL GROUP BY player ORDER BY MIN(id)""",
            (number,),
        )
        return {row[0]: Seat(*row) for row in rows}

    def balance(self, number):
        return sum(s.stake - (s.payout or 0) for s in self.seats(number).values())

    def requests(self, number, *, pending=True, player=None):
        conditions = ["session=?"]
        params = [number]
        if pending:
            conditions.append("state='pending'")
        if player is not None:
            conditions.append("player=?")
            params.append(player)
        rows = self.db.execute(
            """SELECT id,session,player,submitted_by,banker,cents,
            CASE WHEN EXISTS (SELECT 1 FROM entries WHERE request=requests.id AND void_by IS NOT NULL)
                 THEN 'voided' ELSE state END, created
            FROM requests WHERE """
            + " AND ".join(conditions)
            + " ORDER BY id",
            params,
        )
        return [Request(*row) for row in rows]

    def check_buyin(self, guild, number, actor, player, amount, *, manager=False):
        cents = parse_amount(amount)
        table = self._active(guild, number)
        if actor not in (player, table.banker) and not manager:
            raise PokerError("Submit your own buy-in only.")
        seat = self.seats(number).get(player)
        if seat and seat.payout is not None:
            raise PokerError("This player has already cashed out of this session.")
        waiting = self.requests(number, player=player)
        if waiting:
            raise PokerError(f"Request #{waiting[0].id} is still pending. Check /session status.")
        return cents

    def submit(self, guild, number, actor, player, amount, *, manager=False, payee=None):
        with self._write():
            cents = self.check_buyin(guild, number, actor, player, amount, manager=manager)
            table = self.session(guild)
            if payee is not None and table.banker != payee:
                raise PokerError("The banker changed. Check /session status before proceeding.")
            self.db.execute(
                """INSERT INTO requests(session,player,submitted_by,banker,cents)
                VALUES(?,?,?,?,?)""",
                (number, player, actor, table.banker, cents),
            )
            return self.requests(number, player=player)[0]

    def decide(self, guild, number, actor, request, decision):
        if decision not in ("approved", "rejected", "cancelled"):
            raise PokerError("Unknown decision.")
        cancel = decision == "cancelled"
        with self._write():
            self._active(guild, number, None if cancel else actor, ready=not cancel)
            row = self.db.execute(
                """SELECT id,session,player,submitted_by,banker,cents,state,created
                FROM requests WHERE session=? AND id=?""",
                (number, request),
            ).fetchone()
            if not row:
                raise PokerError("Request not found in this session.")
            item = Request(*row)
            if cancel and actor not in (item.player, item.submitted_by):
                raise PokerError("Only the player or submitter can cancel this request.")
            if item.state != "pending":
                raise PokerError(f"Request #{request} was already {item.state}.")
            self.db.execute(
                """UPDATE requests SET state=?, decided_by=?, decided=CURRENT_TIMESTAMP
                WHERE id=?""",
                (decision, actor, request),
            )
            entry = None
            if decision == "approved":
                entry = self.db.execute(
                    """INSERT INTO entries(guild,player,actor,kind,cents,session,request)
                    VALUES(?,?,?,'buyin',?,?,?)""",
                    (guild, item.player, actor, item.cents, number, request),
                ).lastrowid
            return replace(item, state=decision), entry

    def cashout(self, guild, number, actor, player, amount):
        cents = parse_amount(amount, cashout=True)
        with self._write():
            self._active(guild, number, actor)
            if self.requests(number, player=player):
                raise PokerError("Resolve this player's pending buy-in before cashing out.")
            seat = self.seats(number).get(player)
            if not seat or seat.payout is not None:
                raise PokerError("No open approved buy-in for this player.")
            balance = self.balance(number)
            if cents > balance:
                raise PokerError(f"Only {money(balance)} remains in the bank. Check /session status.")
            entry = self.db.execute(
                """INSERT INTO entries(guild,player,actor,kind,cents,session)
                VALUES(?,?,?,'cashout',?,?)""",
                (guild, player, actor, cents, number),
            ).lastrowid
            return f"Entry #{entry} · Paid {money(cents)} · Session P&L {money(cents - seat.stake)}"

    def undo(self, guild, number, actor, player, entry):
        with self._write():
            self._active(guild, number, actor)
            seat = self.seats(number).get(player)
            if not seat or seat.last_entry != entry:
                raise PokerError(
                    "Only the latest active entry for this player can be undone. Check /session status."
                )
            self.db.execute(
                "UPDATE entries SET void_by=?, void_at=CURRENT_TIMESTAMP WHERE id=?", (actor, entry)
            )
            if self.balance(number) < 0:
                raise PokerError("Undo would overdraw the bank. Correct the affected payouts first.")
            return f"Voided entry #{entry}. Bank {money(self.balance(number))}."

    def end(self, guild, number, actor, *, manager=False):
        with self._write():
            table = self._active(guild, number, ready=False)
            if actor != table.banker and not manager:
                raise PokerError("Only the banker or a server manager can end the session.")
            if self.requests(number):
                raise PokerError("Resolve all pending requests first. Check /pending.")
            if any(s.payout is None for s in self.seats(number).values()):
                raise PokerError("Cash out every player first. Use 0 for a bust. Check /session status.")
            balance = self.balance(number)
            if balance:
                raise PokerError(
                    f"Bank still holds {money(balance)}. Correct payouts with /undo before closing."
                )
            self.db.execute(
                "UPDATE sessions SET ended=CURRENT_TIMESTAMP, ended_by=? WHERE id=?", (actor, number)
            )

    def history(self, guild, player):
        return self.db.execute(
            """SELECT id, kind, cents, created FROM entries
            WHERE guild=? AND player=? AND void_by IS NULL ORDER BY id""",
            (guild, player),
        ).fetchall()

    def report(self, guild, player):
        stake = 0
        results = []
        for _, kind, cents, _ in self.history(guild, player):
            if kind == "buyin":
                stake += cents
            else:
                results.append(cents - stake)
                stake = 0
        return results, stake

    def audit(self, guild, number, actor, *, manager=False):
        table = self.session(guild, number)
        if table.banker != actor and not manager:
            raise PokerError("Only the banker or a server manager can view this log.")
        lines = [f"Session {table.id} | Server {guild} | Discord user IDs | Times in UTC"]
        for banker, by, at, accepted in self.db.execute(
            """SELECT banker,assigned_by,created,accepted
                FROM assignments WHERE session=? ORDER BY id""",
            (table.id,),
        ):
            lines.append(f"{at} | {by} assigned banker {banker} | accepted {accepted or 'never'}")
        for rid, player, by, payee, cents, at, state, decider, decided in self.db.execute(
            """
                SELECT id,player,submitted_by,banker,cents,created,state,decided_by,decided
                FROM requests WHERE session=? ORDER BY id""",
            (table.id,),
        ):
            note = " (self-confirmed)" if player == decider and state == "approved" else ""
            outcome = f"{state} by {decider} at {decided}{note}" if decided else "pending"
            lines.append(
                f"{at} | Request #{rid} | player {player} | {money(cents)} | submitted by {by} "
                f"| payable to {payee} | {outcome}"
            )
        for eid, player, by, kind, cents, at, request, void_by, void_at in self.db.execute(
            """
                SELECT id,player,actor,kind,cents,created,request,void_by,void_at
                FROM entries WHERE session=? ORDER BY id""",
            (table.id,),
        ):
            source = f"request #{request}" if request else ("carried in" if kind == "buyin" else "payout")
            void = f" | VOID by {void_by} at {void_at}" if void_by else ""
            lines.append(
                f"{at} | Entry #{eid} | player {player} | {kind} {money(cents)} | {source} | by {by}{void}"
            )
        lines.append("Player totals (excluding pending and voided entries)")
        seats = self.seats(table.id)
        for seat in seats.values():
            result = (
                "still playing"
                if seat.payout is None
                else (f"paid {money(seat.payout)} | P&L {money(seat.payout - seat.stake)}")
            )
            lines.append(f"{seat.player} | in {money(seat.stake)} | {result}")
        if table.ended:
            (by,) = self.db.execute("SELECT ended_by FROM sessions WHERE id=?", (table.id,)).fetchone()
            lines.append(f"{table.ended} | Closed by {by}")
        total = sum(s.stake for s in seats.values())
        paid = sum(s.payout or 0 for s in seats.values())
        lines.append(
            f"Total in {money(total)} | Total paid {money(paid)} | Bank balance {money(total - paid)}"
        )
        return "\n".join(lines)
