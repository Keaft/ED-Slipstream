import sys
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import capi, queries  # noqa: E402
from tests.fake_journals import JournalWriter  # noqa: E402
from tests.test_core import Base  # noqa: E402

CARRIER = {
    "name": {"callsign": "J1H-8TM", "vanityName": "48595045 52494F4E".replace(" ", "")},
    "currentStarSystem": "Rusalkyries", "balance": "10815000000", "fuel": "486", "state": "normalOperation",
    "dockingAccess": "all",
    "capacity": {"crew": 6050, "freeSpace": 16950, "cargoForSale": 0},
    "finance": {"bankBalance": "10815000000", "maintenance": 1500000, "servicesCost": 400000, "jumpsCost": 0},
    "marketFinances": {"allTimeProfit": 123456},
    "orders": {"commodities": {"sales": [{"name": "gold", "stock": 5, "price": 43801}],
                               "purchases": [{"name": "tritium", "total": 2000, "outstanding": 2000, "price": 70238}]}},
}


class TestCapi(Base):
    def test_summary_survives_missing_fields_and_decodes_the_name(self):
        self.assertIsNone(capi.summarize({})["balance"])
        s = capi.summarize(CARRIER)
        self.assertEqual((s["name"], s["callsign"], s["balance"]), ("HYPERION", "J1H-8TM", 10815000000))
        self.assertEqual(s["finance"]["maintenance"], 1_500_000)
        self.assertEqual(s["purchases"][0]["price"], 70238)

    def test_reading_from_edmc_feeds_the_carrier_page(self):
        w = JournalWriter(self.jdir, datetime(2026, 11, 29, 21, 0, tzinfo=timezone.utc), "Keaft", "F9")
        w.ev("CarrierStats", CarrierID=77, Callsign="J1H-8TM", Name="HYPERION", DockingAccess="all", FuelLevel=1,
             SpaceUsage={}, Finance={"CarrierBalance": 1000}, Crew=[])
        w.close()
        self.ing.scan()
        lock = threading.Lock()
        self.assertTrue(capi.ingest(self.database, lock, "Keaft", CARRIER))
        self.assertFalse(capi.ingest(self.database, lock, "Keaft", CARRIER))        # same reading: not repeated
        self.assertFalse(capi.ingest(self.database, lock, None, CARRIER))           # no commander known yet
        self.assertFalse(capi.ingest(self.database, lock, "Keaft", {"unrelated": 1}))
        info = queries.carrier_info(self.conn, "Keaft")
        self.assertEqual(info["frontier"]["finance"]["maintenance"], 1_500_000)
        self.assertEqual(queries.carrier_series(self.conn, "Keaft", True)["balance"][-1][1], 10815000000)
        win = queries.carrier_window(self.conn, "Keaft", "2000", "9999")
        self.assertEqual(win["entries"][0]["category"], "Frontier reading")


if __name__ == "__main__":
    unittest.main()
