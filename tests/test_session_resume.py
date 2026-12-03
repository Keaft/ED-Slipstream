import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import queries  # noqa: E402
from tests.fake_journals import JournalWriter, bounty  # noqa: E402
from tests.test_core import Base  # noqa: E402


class TestResume(Base):
    def play(self, restart_after):
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Crashy", "F55")
        w.ev("LoadGame", Commander="Crashy", Ship="python", ShipID=1, Credits=1_000_000)
        for _ in range(3):
            bounty(w, "Gang A", 100_000, dt=600)               # three kills over half an hour; then the game crashes (no Shutdown)
        self.cut = w.t
        w.ev("LoadGame", dt=restart_after, Commander="Crashy", Ship="python", ShipID=1, Credits=1_300_000)
        bounty(w, "Gang A", 100_000, dt=600)
        w.close()
        self.ing.scan()

    def sessions(self):
        return self.conn.execute("SELECT * FROM sessions WHERE cmdr='Crashy' ORDER BY id").fetchall()

    def test_quick_restart_carries_on(self):
        self.play(restart_after=600)                            # back after ten minutes
        (s,) = self.sessions()
        self.assertEqual(s["gap_s"], 600)
        self.assertIsNone(s["end_ts"])
        sb = queries.session_bounties(self.conn, "Crashy")
        self.assertEqual(sb["kills"], 4)                        # nothing lost in the crash
        self.assertEqual(sb["total"], 400_000)
        # 50 minutes from the first event to the last, minus the ten the game was down
        ses = queries.income(self.conn, "Crashy", now=datetime(2026, 12, 1, 7, 30, tzinfo=timezone.utc))["session"]
        self.assertAlmostEqual(ses["hours"], 40 / 60, places=2)

    def test_long_break_is_a_new_session(self):
        self.play(restart_after=3 * 3600)
        a, b = self.sessions()
        self.assertEqual((a["gap_s"], b["gap_s"]), (0, 0))
        self.assertIsNotNone(a["end_ts"])
        self.assertEqual(queries.session_bounties(self.conn, "Crashy")["kills"], 1)


if __name__ == "__main__":
    unittest.main()


class TestSeparateDays(Base):
    def test_each_day_is_its_own_session(self):
        from datetime import timedelta
        t = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
        for d in range(4):                                       # every journal file opens with Commander, then LoadGame seconds later
            w = JournalWriter(self.jdir, t + timedelta(days=d), "Daily", "F5")
            w.ev("LoadGame", Commander="Daily", Ship="python", ShipID=1, Credits=1)
            for _ in range(3):
                bounty(w, "G", 1000, dt=300)
            w.ev("Shutdown")
            w.close()
        self.ing.scan()
        rows = self.conn.execute("SELECT start_ts, gap_s FROM sessions WHERE cmdr='Daily' ORDER BY id").fetchall()
        self.assertEqual(len(rows), 4)
        self.assertEqual([r["gap_s"] for r in rows], [0, 0, 0, 0])

    def test_crash_across_two_files_still_merges(self):
        from datetime import timedelta
        t = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)
        w = JournalWriter(self.jdir, t, "Daily", "F5")
        w.ev("LoadGame", Commander="Daily", Ship="python", ShipID=1, Credits=1)
        bounty(w, "G", 1000, dt=300)
        w.close()                                                # crash: no Shutdown
        w = JournalWriter(self.jdir, t + timedelta(minutes=12), "Daily", "F5")
        w.ev("LoadGame", Commander="Daily", Ship="python", ShipID=1, Credits=1)
        bounty(w, "G", 1000, dt=300)
        w.close()
        self.ing.scan()
        rows = self.conn.execute("SELECT gap_s FROM sessions WHERE cmdr='Daily'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0]["gap_s"], 300)


class TestPlayTime(Base):
    def test_long_silence_is_not_play_time(self):
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Afk", "F56")
        w.ev("LoadGame", Commander="Afk", Ship="python", ShipID=1, Credits=1_000_000)
        bounty(w, "Gang A", 600_000, dt=300)
        bounty(w, "Gang A", 600_000, dt=3 * 3600)               # three hours with nothing, then back at it
        bounty(w, "Gang A", 600_000, dt=600)
        w.ev("RedeemVoucher", dt=5, Type="bounty", Amount=1_800_000, Factions=[{"Faction": "X", "Amount": 1_800_000}])
        w.close()
        self.ing.scan()
        s = self.conn.execute("SELECT * FROM sessions WHERE cmdr='Afk'").fetchone()
        self.assertEqual(s["idle_s"], 3 * 3600 - 20 * 60)        # only the first twenty minutes of a silence count as play
        now = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
        ses = queries.income(self.conn, "Afk", now=now)["session"]
        self.assertAlmostEqual(ses["hours"], 3.5, places=1)
        self.assertAlmostEqual(ses["play_hours"], 3.5 - (3 * 3600 - 1200) / 3600, places=1)
        self.assertEqual(ses["basis"], "clock")
        self.assertEqual(ses["per_hour"], ses["per_hour_clock"])
        self.assertGreater(ses["per_hour_play"], ses["per_hour_clock"] * 3)
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('rate_basis','play')")
        ses = queries.income(self.conn, "Afk", now=now)["session"]
        self.assertEqual((ses["basis"], ses["per_hour"]), ("play", ses["per_hour_play"]))

    def test_no_idle_in_a_busy_session(self):
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Busy", "F57")
        w.ev("LoadGame", Commander="Busy", Ship="python", ShipID=1, Credits=1_000_000)
        for _ in range(4):
            bounty(w, "Gang A", 100_000, dt=600)
        w.close()
        self.ing.scan()
        self.assertEqual(self.conn.execute("SELECT idle_s FROM sessions WHERE cmdr='Busy'").fetchone()[0], 0)
