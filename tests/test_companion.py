import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import queries  # noqa: E402
from edslipstream.livefiles import LiveFiles  # noqa: E402
from tests.test_core import Base  # noqa: E402


class TestCompanionFiles(Base):
    def put(self, name, obj):
        (self.jdir / name).write_text(json.dumps(obj), encoding="utf-8")

    def test_status_fuel_and_pips(self):
        self.put("Status.json", {"timestamp": "2026-11-29T21:53:46Z", "Flags": 16842757, "Pips": [2, 8, 2],
                                 "Fuel": {"FuelMain": 16.0, "FuelReservoir": 0.5}, "Balance": 20584434354})
        lf = LiveFiles(self.jdir); lf.poll()
        s = lf.status_summary()
        self.assertEqual((s["fuel_main"], s["pips"], s["balance"]), (16.0, [2, 8, 2], 20584434354))

    def test_power_applied_to_flown_ship(self):
        self.put("ModulesInfo.json", {"timestamp": "t", "Modules": [
            {"Slot": "MainEngines", "Item": "x", "Power": 4.1328, "Priority": 0},
            {"Slot": "FrameShiftDrive", "Item": "x", "Power": 0.69, "Priority": 1},
            {"Slot": "NoSuchSlot", "Power": 9.0}]})
        lf = LiveFiles(self.jdir); lf.poll()
        flown = queries.commander(self.conn, "Jameson")["ship_id"]
        d = queries.ship_detail(self.conn, "Jameson", flown, lf.get("ModulesInfo.json"))
        core = {m["slot"]: m for m in d["modules"]["core"]}
        if "MainEngines" in core:
            self.assertEqual(core["MainEngines"]["power"], 4.13)
            self.assertEqual(core["MainEngines"]["power_group"], 1)
        self.assertIsNotNone(d["power"])
        self.assertNotIn("power", queries.ship_detail(self.conn, "Jameson", flown))

    def test_shipyard_only_at_this_carrier(self):
        self.put("Shipyard.json", {"timestamp": "t", "StationName": "J1H-8TM", "StarSystem": "Kammato",
                                   "PriceList": [{"id": 0, "ShipType": "mandalay", "ShipPrice": 39013399}]})
        lf = LiveFiles(self.jdir); lf.poll()
        st = queries.carrier_station({"callsign": "J1H-8TM"}, lf)
        self.assertEqual(st["ships"], [{"type": "Mandalay", "price": 39013399}])
        self.assertIsNone(queries.carrier_station({"callsign": "ZZZ-999"}, lf))
        self.assertIsNone(queries.carrier_station(None, lf))

    def test_ship_locker(self):
        self.put("ShipLocker.json", {"timestamp": "t", "Items": [], "Components": [], "Data": [], "Consumables": [
            {"Name": "healthpack", "Name_Localised": "Medkit", "Count": 100},
            {"Name": "energycell", "Count": 0}]})
        lf = LiveFiles(self.jdir); lf.poll()
        k = queries.ship_locker(lf)
        self.assertEqual(k["consumables"], [{"name": "Medkit", "count": 100}])
        self.assertEqual(k["total"], 100)


if __name__ == "__main__":
    unittest.main()


class TestHugeMissionIds(Base):
    def test_ids_above_int64_are_stored(self):
        from tests.fake_journals import JournalWriter
        from datetime import datetime, timezone
        big = 18_000_000_000_000_000_000
        w = JournalWriter(self.jdir, datetime.now(timezone.utc), "Jameson")
        w.ev("MissionAccepted", MissionID=big, Name="Mission_Massacre", Faction="X", KillCount=5, TargetFaction="Y", Reward=1, Expiry="2030-01-01T00:00:00Z")
        w.ev("Missions", Active=[{"MissionID": big, "Name": "Mission_Massacre", "PassengerMission": False, "Expires": 1000}],
             Failed=[], Complete=[])
        w.ev("Missions", Active=[{"MissionID": big + 1, "Name": "Mission_Massacre", "PassengerMission": False, "Expires": 1000}],
             Failed=[], Complete=[])
        w.close()
        self.ing.scan()
        n = self.conn.execute("SELECT COUNT(*) FROM missions WHERE mission_id < 0").fetchone()[0]
        self.assertEqual(n, 2)
