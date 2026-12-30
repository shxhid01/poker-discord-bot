import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from ledger import Ledger, money, parse_amount


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(":memory:")
        self.addCleanup(self.db.db.close)
        self.table = self.db.start(1, 111, 20, 30)
        self.n = self.table.id

    def open(self):
        self.db.accept(1, self.n, 30)

    def buy(self, player, amount):
        item = self.db.submit(1, self.n, player, player, amount)
        _, entry = self.db.decide(1, self.n, 30, item.id, "approved")
        return entry

    def test_banker_required(self):
        with self.assertRaises(ValueError):
            self.db.start(1, 111, 20, 31)
        with self.assertRaises(ValueError):
            self.db.accept(1, self.n, 20)
        with self.assertRaises(ValueError):
            self.db.submit(1, self.n, 30, 30, "1")
        self.open()
        with self.assertRaises(ValueError):
            self.open()
        with self.assertRaises(ValueError):
            self.db.end(1, self.n, 41)
        self.db.end(1, self.n, 20, manager=True)
        with self.assertRaises(ValueError):
            self.db.submit(1, self.n, 40, 40, "10")

    def test_pending_excluded_and_banker_only(self):
        self.open()
        with self.assertRaises(ValueError):
            self.db.submit(1, self.n, 40, 41, "10")
        item = self.db.submit(1, self.n, 20, 41, "20", manager=True)
        self.assertEqual(self.db.report(1, 41), ([], 0))
        self.assertEqual(self.db.balance(self.n), 0)
        self.assertEqual(self.db.history(1, 41), [])
        with self.assertRaises(ValueError):
            self.db.submit(1, self.n, 41, 41, "10")
        with self.assertRaises(ValueError):
            self.db.end(1, self.n, 30)
        for actor in (20, 41):
            for outcome in ("approved", "rejected"):
                with self.assertRaises(ValueError):
                    self.db.decide(1, self.n, actor, item.id, outcome)
        self.db.decide(1, self.n, 30, item.id, "approved")
        for actor, action in ((30, "approved"), (30, "rejected"), (41, "cancelled")):
            with self.assertRaises(ValueError):
                self.db.decide(1, self.n, actor, item.id, action)
        self.assertEqual(self.db.report(1, 41), ([], 2000))
        self.assertEqual(len(self.db.history(1, 41)), 1)
        with self.assertRaises(ValueError):
            self.db.cashout(1, self.n, 20, 41, "20")
        with self.assertRaises(ValueError):
            self.db.undo(1, self.n, 20, 41, 1)

    def test_rejected_and_cancelled_requests(self):
        self.open()
        r = self.db.submit(1, self.n, 40, 40, "50")
        with self.assertRaises(ValueError):
            self.db.decide(1, self.n, 41, r.id, "cancelled")
        self.db.decide(1, self.n, 40, r.id, "cancelled")
        second = self.db.submit(1, self.n, 40, 40, "50")
        self.db.decide(1, self.n, 30, second.id, "rejected")
        for item in [r, second]:
            with self.assertRaises(ValueError):
                self.db.decide(1, self.n, 30, item.id, "approved")
        self.db.end(1, self.n, 30)
        self.assertEqual(self.db.history(1, 40), [])
        audit = self.db.audit(1, self.n, 20, manager=True)
        self.assertIn("cancelled by 40", audit)
        self.assertIn("rejected by 30", audit)
        with self.assertRaises(ValueError):
            self.db.audit(1, self.n, 40)

    def test_rebuy_payout_and_new_session(self):
        self.open()
        self.buy(40, "10.01")
        self.buy(30, "20")
        r = self.db.submit(1, self.n, 40, 40, "20")
        with self.assertRaises(ValueError):
            self.db.cashout(1, self.n, 30, 40, "0")
        self.assertEqual(self.db.balance(self.n), 3001)
        self.db.decide(1, self.n, 30, r.id, "approved")
        self.assertEqual(self.db.report(1, 40), ([], 3001))
        self.assertEqual(self.db.balance(self.n), 5001)
        self.db.cashout(1, self.n, 30, 40, "40.5")
        self.assertEqual(self.db.balance(self.n), 951)
        with self.assertRaises(ValueError):
            self.db.submit(1, self.n, 40, 40, "25")
        with self.assertRaises(ValueError):
            self.db.cashout(1, self.n, 30, 40, "1")
        with self.assertRaises(ValueError):
            self.db.cashout(1, self.n, 30, 30, "9.52")
        with self.assertRaises(ValueError):
            self.db.end(1, self.n, 30)
        self.db.cashout(1, self.n, 30, 30, "9.51")
        self.assertEqual(self.db.report(1, 30), ([-1049], 0))
        self.db.end(1, self.n, 30)
        log = self.db.audit(1, self.n, 30)
        self.assertIn("self-confirmed", log)
        self.assertIn("Closed by 30", log)
        self.assertIn("Bank balance $0.00", log)
        old = self.n
        self.n = self.db.start(1, 111, 20, 30).id
        self.open()
        with self.assertRaises(ValueError):
            self.db.undo(1, old, 30, 30, 5)
        self.buy(40, "10")
        self.buy(30, "1")
        self.db.cashout(1, self.n, 30, 40, "0")
        self.db.cashout(1, self.n, 30, 30, "11")
        self.db.end(1, self.n, 30)
        self.assertEqual(self.db.report(1, 40), ([1049, -1000], 0))
        self.assertEqual(self.db.report(2, 40), ([], 0))

    def test_correction_cannot_overdraw(self):
        self.open()
        entry = self.buy(40, "15")
        other = self.buy(41, "10")
        self.db.cashout(1, self.n, 30, 41, "21")
        with self.assertRaises(ValueError):
            self.db.undo(1, self.n, 30, 40, entry)
        self.assertEqual(self.db.balance(self.n), 400)
        self.db.cashout(1, self.n, 30, 40, "3")
        with self.assertRaisesRegex(ValueError, "still holds"):
            self.db.end(1, self.n, 30)
        with self.assertRaises(ValueError):
            self.db.undo(1, self.n, 30, 41, other)
        latest = self.db.seats(self.n)[40].last_entry
        self.db.undo(1, self.n, 30, 40, latest)
        self.assertEqual(self.db.report(1, 40), ([], 1500))
        self.db.cashout(1, self.n, 30, 40, "4")
        self.db.end(1, self.n, 30)
        self.assertIn("VOID by 30", self.db.audit(1, self.n, 30))

    def test_handover(self):
        self.open()
        item = self.db.submit(1, self.n, 40, 40, "25")
        self.db.handover(1, self.n, 20, 31, 112)
        for actor in (30, 31):
            with self.assertRaises(ValueError):
                self.db.decide(1, self.n, actor, item.id, "approved")
        self.db.accept(1, self.n, 31)
        with self.assertRaises(ValueError):
            self.db.submit(1, self.n, 41, 41, "1", payee=30)
        with self.assertRaises(ValueError):
            self.db.decide(1, self.n, 30, item.id, "approved")
        self.db.decide(1, self.n, 31, item.id, "approved")
        self.assertIn("payable to 30 | approved by 31", self.db.audit(1, self.n, 31))
        self.assertEqual(self.db.session(1).channel, 112)

    def test_server_isolation(self):
        self.open()
        other = self.db.start(2, 222, 20, 30)
        self.db.accept(2, other.id, 30)
        item = self.db.submit(1, self.n, 40, 40, "25")
        for n in [self.n, other.id]:
            with self.assertRaises(ValueError):
                self.db.decide(2, n, 30, item.id, "approved")
        with self.assertRaises(ValueError):
            self.db.audit(2, self.n, 30, manager=True)
        self.assertEqual(self.db.requests(other.id), [])
        self.assertEqual(self.db.requests(self.n), [item])

    def test_amounts(self):
        for value in ["-10", "0", "1.001", "nan", "1e4", "", "1,000", "1000000000"]:
            with self.assertRaises(ValueError):
                parse_amount(value)
        self.assertEqual(parse_amount(" 25.5 "), 2550)
        self.assertEqual(parse_amount("0", cashout=True), 0)
        self.assertEqual(money(-100001), "-$1,000.01")


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"

    def connect(self):
        db = Ledger(self.path)
        self.addCleanup(db.db.close)
        return db

    def test_migration_and_restart(self):
        old = sqlite3.connect(self.path)
        old.execute("""CREATE TABLE entries(id INTEGER PRIMARY KEY, guild INTEGER, player INTEGER,
            actor INTEGER, kind TEXT, cents INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP,
            void_by INTEGER, void_at TEXT)""")
        old.executemany(
            "INSERT INTO entries(guild,player,actor,kind,cents) VALUES(1,40,20,?,?)",
            [("buyin", 500), ("cashout", 400), ("buyin", 800), ("buyin", 200)],
        )
        old.commit()
        old.close()
        db = self.connect()
        n = db.start(1, 111, 20, 30).id
        self.assertEqual(db.balance(n), 1000)
        db.accept(1, n, 30)
        item = db.submit(1, n, 40, 40, "20")
        db.db.close()
        reopened = self.connect()
        self.assertEqual(reopened.report(1, 40), ([-100], 1000))
        self.assertEqual(reopened.requests(n), [item])
        reopened.decide(1, n, 30, item.id, "approved")
        reopened.cashout(1, n, 30, 40, "30")
        reopened.end(1, n, 30)
        self.assertEqual(reopened.report(1, 40), ([-100, 0], 0))
        self.assertIn("carried in", reopened.audit(1, n, 30))
        self.assertEqual(reopened.balance(reopened.start(1, 111, 20, 30).id), 0)

    def test_concurrent_approval(self):
        db = self.connect()
        n = db.start(1, 111, 20, 30).id
        db.accept(1, n, 30)
        item = db.submit(1, n, 40, 40, "10")
        barrier = Barrier(2)

        def approve():
            other = Ledger(self.path)
            try:
                barrier.wait(timeout=5)
                other.decide(1, n, 30, item.id, "approved")
                return True
            except ValueError:
                return False
            finally:
                other.db.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(approve) for _ in range(2)]
            self.assertCountEqual([r.result() for r in results], [False, True])
        self.assertEqual(db.balance(n), 1000)
        self.assertEqual(len(db.history(1, 40)), 1)
        self.assertEqual(db.db.execute("PRAGMA integrity_check").fetchone(), ("ok",))


if __name__ == "__main__":
    unittest.main()
