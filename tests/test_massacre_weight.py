"""Massacre kill counting when the "kills per bounty" belief is wrong, and when the game counts kills we never saw."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import queries  # noqa: E402
from edslipstream.features import missions as M  # noqa: E402
from tests.fake_journals import JournalWriter  # noqa: E402
from tests.test_core import Base, bounty  # noqa: E402

TARGET = "Drug Empire"


class Stack(Base):
    def setUp(self):
        super().setUp()
        self.w = JournalWriter(self.jdir, datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc), "Keaft", "F1")
        self.w.ev("LoadGame", Commander="Keaft", Ship="python", ShipID=1, Credits=1)
        self.ids = {}

    def mission(self, mid, giver, kills):
        self.ids[mid] = kills
        self.w.ev("MissionAccepted", dt=5, MissionID=mid, Name="Mission_Massacre", LocalisedName="Massacre", Faction=giver,
                  TargetType="$MissionUtil_FactionTag_Pirate;", TargetType_Localised="Pirates", TargetFaction=TARGET, KillCount=kills,
                  Reward=1_000_000, DestinationSystem="Keian Gu", Expiry="2027-01-06T00:00:00Z")

    def kills(self, n):
        for _ in range(n):
            bounty(self.w, TARGET, dt=20)

    def redirect(self, mid):
        self.w.ev("MissionRedirected", dt=2, MissionID=mid, Name="Mission_Massacre", NewDestinationStation="Home Base")

    def read(self):
        self.w.close()
        self.ing.scan()
        return {r["mission_id"]: r for r in self.conn.execute("SELECT * FROM missions WHERE is_massacre=1")}

    def progress(self, mid):
        return queries._progress(self.conn.execute("SELECT * FROM missions WHERE mission_id=?", (mid,)).fetchone())

    def weight(self):
        return M.get_weight(self.conn, "Keaft")


class TestWeight(Stack):
    def test_a_stale_double_weight_does_not_leak_into_a_new_stack(self):
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('kill_weight:Keaft', '2')")
        self.mission(1, "Giver A", 117)
        self.kills(40)
        self.read()
        self.assertEqual(self.weight(), 1)
        self.assertEqual(self.progress(1), 40)                  # not 80

    def test_the_first_objective_complete_corrects_a_wrong_weight(self):
        self.mission(1, "Giver A", 15)
        self.mission(2, "Giver A", 17)
        self.mission(3, "Giver B", 20)
        self.w.close()
        self.ing.scan()
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('kill_weight:Keaft', '2')")   # believed double, wrongly
        self.w = JournalWriter(self.jdir, datetime(2026, 12, 30, 2, 0, tzinfo=timezone.utc), "Keaft", "F1")
        self.w.ev("LoadGame", Commander="Keaft", Ship="python", ShipID=1, Credits=1)
        self.kills(15)
        self.redirect(1)                                        # the game: 15 kills done, objective complete
        self.read()
        self.assertEqual(self.weight(), 1)
        self.assertEqual(self.progress(2), 0)                   # nothing has reached the second mission of that giver
        self.assertEqual(self.progress(3), 15)
        st = queries.massacre(self.conn, "Keaft")["stacks"][0]
        self.assertEqual(st["kills_remaining"], 17)             # Giver A still needs 32 in all, 15 done

    def test_a_double_counting_stack_is_learned_and_rebuilt(self):
        self.mission(1, "Giver A", 15)
        self.mission(2, "Giver B", 40)
        self.kills(8)
        self.redirect(1)                                        # 15 kills done after only 8 bounties
        self.kills(4)
        self.read()
        self.assertEqual(self.weight(), 2)
        self.assertEqual(self.progress(2), 24)                  # 12 bounties, two kills each

    def test_a_hand_calibrated_stack_is_not_second_guessed(self):
        self.mission(1, "Giver A", 15)
        self.conn.execute("UPDATE missions SET adjust=5 WHERE mission_id=1")
        self.kills(10)
        self.redirect(1)
        self.read()
        self.assertEqual(self.weight(), 1)


class TestUnseenKills(Stack):
    def test_kills_without_a_bounty_line_are_counted_for_the_other_givers(self):
        self.mission(1, "Giver A", 30)
        self.mission(2, "Giver B", 30)
        self.mission(3, "Giver B", 10)
        self.kills(20)
        self.w.ev("MissionRedirected", dt=2, MissionID=1, Name="Mission_Massacre")   # 30 kills reported, only 20 seen
        self.read()
        self.assertEqual(self.progress(1), 30)
        self.assertEqual(self.progress(2), 30)                  # the ten unseen kills counted for giver B as well
        self.assertEqual(self.progress(3), 0)
        drift = self.conn.execute("SELECT redirect_drift FROM missions WHERE mission_id=1").fetchone()[0]
        self.assertEqual(drift, 10)


if __name__ == "__main__":
    unittest.main()
