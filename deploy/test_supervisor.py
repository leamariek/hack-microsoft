"""Risks covered: two stream readers at once (lease), and losing WAL data in the snapshot/restore cycle."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import supervisor as s  # noqa: E402


class Lease(unittest.TestCase):
    def test_second_holder_waits_until_release_or_stale(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "lease.json"
            self.assertTrue(s.lease_try(p, "old", now=1000))
            self.assertFalse(s.lease_try(p, "new", now=1030, stale=90))
            self.assertTrue(s.lease_try(p, "old", now=1060))  # renewal
            s.lease_release(p, "new")  # a non-holder cannot release
            self.assertFalse(s.lease_try(p, "new", now=1100, stale=90))
            self.assertTrue(s.lease_try(p, "new", now=1151, stale=90))  # stale after a crash
            s.lease_release(p, "new")
            self.assertFalse(p.exists())


class Snapshot(unittest.TestCase):
    def test_wal_rows_survive_snapshot_and_restore_replaces_stale_wal(self):
        with tempfile.TemporaryDirectory() as td:
            app, data, app2 = Path(td) / "app", Path(td) / "data", Path(td) / "app2"
            (app / "ground").mkdir(parents=True)
            live = sqlite3.connect(app / "ground/match.db")
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("PRAGMA wal_autocheckpoint=0")
            live.execute("CREATE TABLE packets(seq INTEGER)")
            live.executemany("INSERT INTO packets VALUES (?)", [(i,) for i in range(500)])
            live.commit()  # rows sit in the -wal file, not yet in the main file
            self.assertIn("ground/match.db", s.snapshot(app, data))
            live.close()
            (app2 / "ground").mkdir(parents=True)
            (app2 / "ground/match.db-wal").write_bytes(b"stale")
            s.restore(app2, data)
            self.assertFalse((app2 / "ground/match.db-wal").exists())
            n = sqlite3.connect(app2 / "ground/match.db").execute("SELECT COUNT(*) FROM packets").fetchone()[0]
            self.assertEqual(n, 500)


if __name__ == "__main__":
    unittest.main()
