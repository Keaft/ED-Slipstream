import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import queries  # noqa: E402
from tests.fake_journals import JournalWriter  # noqa: E402
from tests.test_core import Base  # noqa: E402


class TestCombat(Base):
    def setUp(self):
        super().setUp()
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Fighter", "F77")
        w.ev("LoadGame", Commander="Fighter", Ship="python", ShipID=1, Credits=1_000_000)
        w.ev("Location", StarSystem="Bibaridji", Docked=False)
        for i in range(3):
            w.ev("Bounty", Rewards=[{"Faction": "Pirates A", "Reward": 100_000}], Target="independentfighter",
                 Target_Localised="Eagle", VictimFaction="Gang A", TotalReward=100_000)
        w.ev("FactionKillBond", Reward=40_000, AwardingFaction="Fed", VictimFaction="Imps")
        w.ev("RedeemVoucher", Type="bounty", Amount=300_000, Factions=[{"Faction": "Pirates A", "Amount": 300_000}])
        w.ev("RedeemVoucher", Type="CombatBond", Amount=40_000, Faction="Fed")
        w.ev("BuyAmmo", Cost=5_000)
        w.ev("RepairAll", Cost=20_000)
        w.ev("Resurrect", Option="rebuy", Cost=100_000)
        w.ev("MissionAccepted", Faction="Giver", Name="Mission_Massacre_Elimination", MissionID=9, Expiry="2026-12-09T00:00:00Z",
             TargetFaction="Gang A", KillCount=5, Reward=2_000_000, DestinationSystem="Bibaridji", DestinationStation="Port")
        w.ev("MissionCompleted", Name="Mission_Massacre_Elimination", MissionID=9, Reward=2_000_000)
        w.ev("MissionCompleted", Name="Mission_Delivery_Boring", MissionID=10, Reward=50_000)
        w.ev("RefuelAll", Cost=1_000)
        w.close()
        self.ing.scan()

    def window(self):
        return queries.combat_window(self.conn, "Fighter", "0000", "9999")

    def test_totals_and_breakdowns(self):
        d = self.window()
        self.assertEqual((d["kills"]["total"], d["kills"]["bounty"], d["kills"]["bond"]), (4, (3, 300_000), (1, 40_000)))
        self.assertEqual(d["income_by_category"], {"Bounties": 300_000, "Combat bonds": 40_000, "Combat missions": 2_000_000})
        self.assertEqual(d["cost_by_category"], {"Rearm": 5_000, "Repairs": 20_000, "Rebuy": 100_000})      # fuel and boring missions are not combat
        self.assertEqual((d["income"], d["costs"], d["net"]), (2_340_000, 125_000, 2_215_000))
        self.assertEqual(d["cost_per_kill"], 31_250)
        self.assertEqual(d["by_type"][0], {"name": "Eagle", "kills": 3, "value": 300_000})
        self.assertEqual([x["name"] for x in d["by_faction"]], ["Gang A", "Imps"])
        self.assertEqual(d["by_system"][0]["name"], "Bibaridji")
        self.assertEqual(len(d["recent"]), 4)
        self.assertEqual(d["entry_count"], 6)
        self.assertEqual(queries.combat_window(self.conn, "Fighter", "2030", "2031")["kills"]["total"], 0)

    def test_series_is_a_running_net(self):
        s = queries.combat_series(self.conn, "Fighter", False)
        self.assertEqual(s["balance"][-1][1], 2_215_000)
        self.assertEqual(sum(v for _, v in s["inflow"]), 2_340_000)
        self.assertEqual(sum(v for _, v in s["outflow"]), 125_000)
        self.assertEqual([f[1] for f in s["flags"]], ["rebuy"])
        self.assertEqual(queries.combat_series(self.conn, "Nobody", False)["n"], 0)

    def test_ordinary_missions_stay_in_missions(self):
        cats = {r[0] for r in self.conn.execute("SELECT category FROM ledger WHERE cmdr='Fighter'")}
        self.assertIn("Missions", cats)
        self.assertIn("Combat missions", cats)


if __name__ == "__main__":
    unittest.main()
