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
        self.assertEqual(ses["scope"], "recent")
        self.assertEqual(ses["recent"]["sessions"], 1)
        self.assertAlmostEqual(ses["per_hour"], ses["recent"]["per_hour"], delta=1000)
        self.assertAlmostEqual(ses["per_hour_session"], ses["per_hour"], delta=1000)   # one session: same either way
        self.assertGreater(ses["per_hour"], ses["per_hour_clock"] * 3)      # clock time would count the three idle hours
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('rate_scope','session')")
        ses = queries.income(self.conn, "Afk", now=now)["session"]
        self.assertEqual((ses["scope"], ses["per_hour"]), ("session", ses["per_hour_session"]))

    def test_recent_averages_across_sessions_and_leaves_old_ones_out(self):
        def play(day, hours_between, pay, fid):
            w = JournalWriter(self.jdir, datetime(2026, 12, day, 6, 0, tzinfo=timezone.utc), "Run", fid)
            w.ev("LoadGame", Commander="Run", Ship="python", ShipID=1, Credits=1_000_000)
            for _ in range(hours_between):
                bounty(w, "Gang A", 1000, dt=900)
            w.ev("RedeemVoucher", dt=5, Type="bounty", Amount=pay, Factions=[{"Faction": "X", "Amount": pay}])
            w.ev("Shutdown", dt=5)
            w.close()
        play(1, 8, 99_000_000, "F70")        # 9 days before "now": outside the recent window
        play(7, 4, 1_000_000, "F71")         # about 1 h of play
        play(8, 8, 3_000_000, "F72")         # about 2 h of play
        self.ing.scan()
        now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        r = queries.income(self.conn, "Run", now=now)["session"]["recent"]
        self.assertEqual(r["sessions"], 2)
        self.assertEqual(r["earned"], 4_000_000)
        self.assertAlmostEqual(r["play_hours"], 3.0, delta=0.1)
        self.assertAlmostEqual(r["per_hour"], 4_000_000 / r["play_hours"], delta=1000)

    def test_no_idle_in_a_busy_session(self):
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Busy", "F57")
        w.ev("LoadGame", Commander="Busy", Ship="python", ShipID=1, Credits=1_000_000)
        for _ in range(4):
            bounty(w, "Gang A", 100_000, dt=600)
        w.close()
        self.ing.scan()
        self.assertEqual(self.conn.execute("SELECT idle_s FROM sessions WHERE cmdr='Busy'").fetchone()[0], 0)
