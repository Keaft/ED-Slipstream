import json
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import overlay, overlaystate, queries  # noqa: E402
from edslipstream.overlaystate import OverlayState, build_lines, trade_state  # noqa: E402
from tests.fake_journals import JournalWriter  # noqa: E402
from tests.test_core import Base  # noqa: E402

TRACK = {"commodity": "Gold", "from_station": "Port A", "from_system": "Sol", "to_station": "Hub B", "to_system": "Alpha",
         "units": 100, "buy": 9000, "sell": 10000, "at": 0}


class TestCargoMissions(Base):
    def setUp(self):
        super().setUp()
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Hauler", "F90")
        w.ev("LoadGame", Commander="Hauler", Ship="type9", ShipID=1, Credits=1_000_000)
        w.ev("Loadout", Ship="type9", ShipID=1, ShipName="", ShipIdent="", CargoCapacity=100, Modules=[])
        w.ev("Location", StarSystem="Sol", Docked=True, StationName="Port A", MarketID=7)
        w.ev("MissionAccepted", MissionID=1, Name="Mission_Delivery", LocalisedName="Deliver steel", Faction="X", Commodity="$Steel_Name;",
             Commodity_Localised="Steel", Count=1200, DestinationSystem="Alpha", DestinationStation="Hub B", Reward=1000000, Expiry="2030-01-01T00:00:00Z")
        w.ev("CargoDepot", MissionID=1, UpdateType="Collect", CargoType="Steel", Count=100, StartMarketID=7, EndMarketID=8,
             ItemsCollected=100, ItemsDelivered=0, TotalItemsToDeliver=1200, Progress=0.0)
        w.ev("CargoDepot", MissionID=1, UpdateType="Deliver", CargoType="Steel", Count=100, StartMarketID=7, EndMarketID=8,
             ItemsCollected=100, ItemsDelivered=100, TotalItemsToDeliver=1200, Progress=0.08)
        w.close()
        self.ing.scan()

    def test_progress_from_cargo_depot(self):
        ms = queries.cargo_missions(self.conn, "Hauler", [])
        self.assertEqual(len(ms), 1)
        m = ms[0]
        self.assertEqual((m["commodity"], m["total"], m["done"], m["collected"], m["depot"]), ("Steel", 1200, 100, 100, True))
        self.assertFalse(m["ready"])
        lines = overlaystate.cargomission_lines(ms)
        self.assertEqual(lines[0]["kind"], "bar")
        self.assertAlmostEqual(lines[0]["frac"], 0.083, places=2)
        self.assertIn("Steel 100/1200", lines[0]["text"])

    def test_plain_delivery_counts_what_is_in_the_hold(self):
        self.conn.execute("UPDATE missions SET cargo_depot=0, cargo_delivered=0")
        held = [{"name": "Steel", "count": 300, "mission": True}, {"name": "Steel", "count": 50, "mission": False}]
        self.assertEqual(queries.cargo_missions(self.conn, "Hauler", held)[0]["done"], 300)

    def test_cargo_now_reads_the_journal_state(self):
        self.assertEqual(queries.cargo_now(self.conn, "Hauler", False)["capacity"], 100)


class TestTradeLines(unittest.TestCase):
    cargo = lambda self, n: {"items": [{"name": "Gold", "count": n}] if n else [], "count": n, "capacity": 100}

    def test_at_origin_asks_for_the_rest(self):
        ts = trade_state(TRACK, self.cargo(40), {"docked": 1, "station": "Port A", "system": "Sol"})
        self.assertTrue(ts["at_from"] and not ts["at_to"])
        lines = overlaystate.trade_lines(ts)
        self.assertIn("Buy 60 Gold here @ 9,000 cr", lines[1]["text"])
        self.assertEqual((lines[2]["kind"], lines[2]["frac"]), ("bar", 0.4))

    def test_loaded_then_sell_at_destination(self):
        full = overlaystate.trade_lines(trade_state(TRACK, self.cargo(100), {"docked": 1, "station": "Port A", "system": "Sol"}))
        self.assertIn("Loaded. Next: Hub B", full[1]["text"])
        sell = overlaystate.trade_lines(trade_state(TRACK, self.cargo(100), {"docked": 1, "station": "Hub B", "system": "Alpha"}))
        self.assertIn("Sell 100 Gold here @ 10,000 cr · ≈ 1,000,000 cr", sell[1]["text"])
        done = overlaystate.trade_lines(trade_state(TRACK, self.cargo(0), {"docked": 1, "station": "Hub B", "system": "Alpha"}))
        self.assertIn("trip done", done[1]["text"])

    def test_en_route_shows_destination(self):
        lines = overlaystate.trade_lines(trade_state(TRACK, self.cargo(100), {"docked": 0}))
        self.assertIn("To: Hub B · Alpha", lines[1]["text"])
        self.assertEqual(lines[-1]["frac"], 1.0)

    def test_mission_cargo_of_the_same_name_is_not_trade_cargo(self):
        c = {"items": [{"name": "Gold", "count": 10, "mission": True}], "count": 10, "capacity": 100}
        self.assertEqual(trade_state(TRACK, c, None)["held"], 0)


class TestBarLayout(unittest.TestCase):
    def test_bar_is_one_row_with_its_fraction(self):
        w, h, items = overlay.layout([overlaystate.bar("40/100 t loaded", 0.4, "warn")], 1.0, lambda s: 7 * len(s), None, 340)
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0][4], items[0][5]), (0.4, "warn"))
        self.assertGreaterEqual(w, 7 * len("40/100 t loaded"))


class TestSnapshotAndTrack(Base):
    def setUp(self):
        super().setUp()
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Hauler", "F91")
        w.ev("LoadGame", Commander="Hauler", Ship="type9", ShipID=1, Credits=1_000_000)
        w.ev("Loadout", Ship="type9", ShipID=1, ShipName="", ShipIdent="", CargoCapacity=100, Modules=[])
        w.ev("Location", StarSystem="Sol", Docked=True, StationName="Port A", MarketID=7)
        w.ev("Cargo", Vessel="Ship", Count=40, Inventory=[{"Name": "gold", "Name_Localised": "Gold", "Count": 40, "Stolen": 0}])
        w.close()
        self.ing.scan()

    def snap(self, mode, track=True, at=0):
        if track:
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('trade_track', ?)", (json.dumps(dict(TRACK, at=at)),))
        st = OverlayState({"groups": {"g1": {"name": "D", "items": [{"w": "trade", "mode": mode}, {"w": "cargo", "mode": mode}]}}})
        return st, st.snapshot(self.conn, "Hauler", True)

    def texts(self, snap):
        return [l["text"] for l in snap["lines"]]

    def test_popup_stays_while_docked_at_an_end(self):
        st, s = self.snap("popup")                        # old pick, no recent event, but docked at the origin
        self.assertTrue(any("Buy 60 Gold here" in t for t in self.texts(s)))
        self.assertFalse(any(t.startswith("Cargo ") for t in self.texts(s)))      # the hold popup needs a recent event

    def test_popup_after_picking_and_after_cargo_events(self):
        self.conn.execute("UPDATE commanders SET docked=0, station=NULL WHERE name='Hauler'")
        _, s = self.snap("popup")
        self.assertEqual([], [t for t in self.texts(s) if t.startswith("Trade")])      # picked long ago, away from both ends
        _, s = self.snap("popup", at=time.time())
        self.assertTrue(any(t.startswith("To: Hub B") for t in self.texts(s)))
        st, _ = self.snap("popup")
        st.listener(self.conn, "Hauler", {"event": "MarketBuy"}, "")
        self.assertTrue(any(t.startswith("Cargo 40/100") for t in self.texts(st.snapshot(self.conn, "Hauler", True))))

    def test_always_and_nothing_tracked(self):
        self.conn.execute("UPDATE commanders SET docked=0, station=NULL WHERE name='Hauler'")
        _, s = self.snap("always")
        self.assertTrue(any(t.startswith("Trade · Gold") for t in self.texts(s)) and any(t.startswith("Cargo 40/100") for t in self.texts(s)))
        self.conn.execute("DELETE FROM meta WHERE key='trade_track'")
        _, s = self.snap("always", track=False)
        self.assertFalse(any(t.startswith("Trade") for t in self.texts(s)))


if __name__ == "__main__":
    unittest.main()
