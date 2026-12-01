import json
import sys
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import colonisation, queries  # noqa: E402
from tests.fake_journals import JournalWriter  # noqa: E402
from tests.test_core import Base  # noqa: E402


class TestRavenClient(unittest.TestCase):
    def client(self, *answers):
        calls = []
        seq = list(answers)

        def opener(url):
            calls.append(url)
            a = seq.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        return colonisation.RavenClient("t", opener=opener, base="https://x.test"), calls

    PROJECT = {"buildId": "abc-1", "buildName": "Hub", "architect": "Keaft", "buildType": "orbital", "complete": False,
               "commodities": {"Steel": 600, "water": 0}, "secret": "ignored"}

    def test_found_and_trimmed(self):
        c, calls = self.client((200, json.dumps(self.PROJECT).encode()))
        r = c.lookup(111, 5, now=1000)
        self.assertEqual(calls, ["https://x.test/api/system/111/5"])
        self.assertEqual(r["state"], "ok")
        p = r["project"]
        self.assertEqual((p["buildName"], p["needs"], p["url"]), ("Hub", {"steel": 600, "water": 0}, "https://ravencolonial.com/#build=abc-1"))
        self.assertNotIn("secret", p)

    def test_cached_and_refresh_is_held_back(self):
        c, calls = self.client((200, json.dumps(self.PROJECT).encode()), (200, json.dumps(self.PROJECT).encode()))
        c.lookup(111, 5, now=1000)
        self.assertTrue(c.lookup(111, 5, now=1100)["cached"])                      # within five minutes
        self.assertTrue(c.lookup(111, 5, force=True, now=1010)["cached"])          # a refresh too soon is refused
        self.assertFalse(c.lookup(111, 5, force=True, now=1040)["cached"])         # a refresh after half a minute goes out
        self.assertEqual(len(calls), 2)

    def test_not_found_and_failures(self):
        c, _ = self.client(urllib.error.HTTPError("u", 404, "nf", {}, None), OSError("offline"), (200, b"not json"))
        self.assertEqual(c.lookup(1, 2, now=0)["state"], "none")
        self.assertEqual(c.lookup(1, 3, now=0)["state"], "error")
        self.assertEqual(c.lookup(1, 4, now=0)["state"], "error")
        c2, calls = self.client(OSError("offline"), (200, json.dumps(self.PROJECT).encode()))
        c2.lookup(1, 2, now=0)
        c2.lookup(1, 2, now=10)                                                    # failures are not retried at once
        self.assertEqual(len(calls), 1)
        self.assertEqual(c2.lookup(1, 2, now=70)["state"], "ok")


class TestDepot(Base):
    def setUp(self):
        super().setUp()
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Builder", "F88")
        w.ev("LoadGame", Commander="Builder", Ship="type9", ShipID=1, Credits=1_000_000)
        w.ev("Location", StarSystem="Colony One", SystemAddress=1234, Docked=True, StationName="Planetary Construction Site: Hub", MarketID=5)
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
        self.assertEqual(x["system_address"], 1234)

    def test_other_system_filtered(self):
        self.assertEqual(queries.colony(self.conn, "Builder", "Elsewhere")["depots"], [])


if __name__ == "__main__":
    unittest.main()
