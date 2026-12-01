import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import colonisation, queries  # noqa: E402
from tests.fake_journals import JournalWriter  # noqa: E402
from tests.test_core import Base  # noqa: E402


class TestRavenDetection(unittest.TestCase):
    def plugins(self, *names):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for n in names:
            d = Path(tmp.name) / n
            d.mkdir()
            if not n.endswith(".disabled"):
                (d / "load.py").write_text("")
        return tmp.name

    def test_found_by_folder_name(self):
        for name in ("EDMC-Ravencolonial", "EDMC-Raven-Colonial-Plugin", "ravencolonial"):
            r = colonisation.find_raven(self.plugins("ED_Slipstream", name))
            self.assertEqual((r["installed"], r["enabled"], r["folder"]), (True, True, name))

    def test_not_there_or_switched_off(self):
        self.assertFalse(colonisation.find_raven(self.plugins("ED_Slipstream", "EDMC-Canonn"))["installed"])
        r = colonisation.find_raven(self.plugins("EDMC-Ravencolonial.disabled"))
        self.assertEqual((r["installed"], r["enabled"]), (True, False))
        self.assertFalse(colonisation.find_raven(None)["checked"])
        self.assertFalse(colonisation.find_raven("/nonexistent/path")["installed"])


class TestDepot(Base):
    def setUp(self):
        super().setUp()
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Builder", "F88")
        w.ev("LoadGame", Commander="Builder", Ship="type9", ShipID=1, Credits=1_000_000)
        w.ev("Location", StarSystem="Colony One", Docked=True, StationName="Planetary Construction Site: Hub", MarketID=5)
        res = [{"Name": "$steel_name;", "Name_Localised": "Steel", "RequiredAmount": 1000, "ProvidedAmount": 400, "Payment": 3000},
               {"Name": "$water_name;", "Name_Localised": "Water", "RequiredAmount": 200, "ProvidedAmount": 200, "Payment": 100}]
        w.ev("ColonisationConstructionDepot", MarketID=5, ConstructionProgress=0.3, ConstructionComplete=False,
             ConstructionFailed=False, ResourcesRequired=res)
        w.ev("ColonisationContribution", MarketID=5, Contributions=[{"Name": "$steel_name;", "Name_Localised": "Steel", "Amount": 100}])
        res[0]["ProvidedAmount"] = 500
        w.ev("ColonisationConstructionDepot", MarketID=5, ConstructionProgress=0.4, ConstructionComplete=False,
             ConstructionFailed=False, ResourcesRequired=res)
        w.close()
        self.ing.scan()

    def test_latest_state_wins(self):
        d = queries.colony(self.conn, "Builder", "Colony One")
        self.assertEqual(d["systems"], ["Colony One"])
        (x,) = d["depots"]
        self.assertEqual((x["required"], x["remaining"], x["given"], x["cost_left"]), (1200, 500, 100, 1_500_000))
        self.assertEqual([r["name"] for r in x["resources"]], ["Steel", "Water"])
        self.assertAlmostEqual(x["progress"], 0.4)

    def test_other_system_filtered(self):
        self.assertEqual(queries.colony(self.conn, "Builder", "Elsewhere")["depots"], [])


if __name__ == "__main__":
    unittest.main()
