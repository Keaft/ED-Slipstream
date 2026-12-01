import json
import sys
import unittest
import zlib
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import eddn, edsm, planner  # noqa: E402
from tests.fake_journals import JournalWriter  # noqa: E402
from tests.test_core import Base  # noqa: E402


def planet(sub, r, **kw):
    return dict({"kind": "planet", "subtype": sub, "radius_km": r, "temp_k": 300, "gravity_g": 1.0, "body_id": 1}, **kw)


class TestSlots(unittest.TestCase):
    def test_guide_rules(self):
        self.assertEqual(planner.ground_slots(planet("Earth-like world", 6400, atmosphere=1, terraformable=0)), 6)   # 4 + 2
        self.assertEqual(planner.ground_slots(planet("High metal content body", 3000, atmosphere=0, geo=1)), 4)      # 2 + 1 HMC + 1 geo
        self.assertEqual(planner.ground_slots(planet("Rocky body", 1000)), 1)
        self.assertEqual(planner.ground_slots(planet("Rocky body", 9000, atmosphere=1, terraformable=1, geo=1)), 7)  # capped
        self.assertEqual(planner.ground_slots(planet("Rocky body", 3000, temp_k=800)), 0)
        self.assertEqual(planner.ground_slots(planet("Rocky body", 3000, gravity_g=3.0)), 0)
        self.assertEqual(planner.ground_slots(planet("Class I gas giant", 60000)), 0)
        self.assertIsNone(planner.ground_slots(planet("Rocky body", None)))


class TestScoring(unittest.TestCase):
    def bodies(self, *ps):
        star = {"kind": "star", "subtype": "G star", "body_id": 0, "dist_ls": 0}
        return [star] + [dict(p, body_id=i + 1, name=f"B{i + 1}", dist_ls=500) for i, p in enumerate(ps)]

    def test_earth_like_wins_population_metal_wins_mining(self):
        elw = planner.evaluate("E", self.bodies(planet("Earth-like world", 6400, atmosphere=1)), 2)
        hmc = planner.evaluate("H", self.bodies(planet("High metal content body", 3500, rings='["Metallic"]', reserve="Pristine", volcanism=1)), 2)
        self.assertGreater(elw["scores"]["population"], hmc["scores"]["population"])
        self.assertGreater(hmc["scores"]["mining"], elw["scores"]["mining"])
        self.assertTrue(any("Earth-like" in r for r in planner.evaluate("E", self.bodies(planet("Earth-like world", 6400, atmosphere=1)), 2, "population")["reasons"]))

    def test_missions_need_room_for_two_stations(self):
        one = planner.evaluate("A", self.bodies(planet("Metal-rich body", 1000)), 2, "missions")
        two = planner.evaluate("B", self.bodies(planet("High metal content body", 3000, atmosphere=0)), 2, "missions")
        self.assertLess(one["score"], two["score"])

    def test_coverage_discounts_incomplete_systems(self):
        b = self.bodies(planet("Earth-like world", 6400, atmosphere=1))
        self.assertLess(planner.evaluate("x", b, 20)["rank_score"], planner.evaluate("x", b, 2)["rank_score"])


class TestFromJournals(Base):
    def setUp(self):
        super().setUp()
        w = JournalWriter(self.jdir, datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc), "Scout", "F99")
        w.ev("LoadGame", Commander="Scout", Ship="python", ShipID=1, Credits=1)
        w.ev("Location", StarSystem="Start", SystemAddress=1, StarPos=[0, 0, 0], Population=0, Docked=False)
        w.ev("FSDJump", StarSystem="Target", SystemAddress=2, StarPos=[6, 0, 0], Population=0, JumpDist=6)
        w.ev("FSSDiscoveryScan", SystemName="Target", SystemAddress=2, BodyCount=2, NonBodyCount=0)
        w.ev("Scan", StarSystem="Target", SystemAddress=2, BodyID=0, BodyName="Target A", StarType="G", DistanceFromArrivalLS=0)
        w.ev("Scan", StarSystem="Target", SystemAddress=2, BodyID=1, BodyName="Target 1", PlanetClass="Earth-like world", DistanceFromArrivalLS=400,
             Landable=False, SurfaceGravity=9.8, SurfaceTemperature=290, Radius=6.4e6, AtmosphereType="Suitable for water-based life",
             TerraformState="", Volcanism="")
        w.ev("FSSBodySignals", BodyName="Target 1", BodyID=1, SystemAddress=2, Signals=[{"Type": "$SAA_SignalType_Biological;", "Count": 3}])
        w.ev("FSDJump", StarSystem="Busy", SystemAddress=3, StarPos=[0, 8, 0], Population=5_000_000, JumpDist=8)
        w.ev("FSDJump", StarSystem="Far", SystemAddress=4, StarPos=[100, 0, 0], Population=0, JumpDist=100)
        w.close()
        self.ing.scan()

    def test_bodies_and_systems_recorded(self):
        (elw,) = [b for b in planner.system_bodies(self.conn, "Target") if b["kind"] == "planet"]
        self.assertEqual((elw["subtype"], elw["atmosphere"], elw["bio"], elw["radius_km"]), ("Earth-like world", 1, 3, 6400))
        self.assertAlmostEqual(elw["gravity_g"], 1.0, places=1)
        self.assertEqual(self.conn.execute("SELECT body_count FROM psys WHERE address=2").fetchone()[0], 2)

    def test_plan_ranks_uninhabited_neighbours_only(self):
        r = planner.plan(self.conn, "Start", 15, "population")
        self.assertEqual([x["system"] for x in r["results"]], ["Target"])
        self.assertEqual(r["inhabited_count"], 1)                       # Busy is inhabited, Far is out of range
        self.assertEqual(r["results"][0]["coverage"], 1.0)
        self.assertEqual(r["results"][0]["ly"], 6.0)
        self.assertGreater(r["results"][0]["scores"]["population"], 40)

    def test_unknown_start(self):
        self.assertEqual(planner.plan(self.conn, "Nowhere")["error"], "unknown_start")


class TestEddnScans(Base):
    def msg(self, body, schema="https://eddn.edcd.io/schemas/journal/1"):
        return zlib.compress(json.dumps({"$schemaRef": schema, "header": {}, "message": body}).encode())

    SCAN = {"event": "Scan", "timestamp": "2026-12-01T00:00:00Z", "StarSystem": "Near", "SystemAddress": 7, "StarPos": [5, 0, 0], "BodyID": 3,
            "BodyName": "Near 3", "PlanetClass": "Water world", "SurfaceGravity": 10.0, "Radius": 5e6, "AtmosphereType": "Thick Water", "DistanceFromArrivalLS": 100}

    def test_only_the_neighbourhood_is_kept(self):
        eddn._anchor["at"] = 0
        self.assertIsNone(eddn.handle(self.conn, self.msg(self.SCAN)))                     # no planner start chosen: nothing stored
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('plan_anchor', '[0,0,0]')")
        eddn._anchor["at"] = 0
        self.assertEqual(eddn.handle(self.conn, self.msg(self.SCAN)), "bodies")
        self.assertIsNone(eddn.handle(self.conn, self.msg(dict(self.SCAN, StarPos=[500, 0, 0], BodyID=4))))   # far away
        eddn.handle(self.conn, self.msg({"timestamp": "t", "StarSystem": "Near", "SystemAddress": 7, "StarPos": [5, 0, 0], "BodyID": 3,
                                         "BodyName": "Near 3", "Signals": [{"Type": "$SAA_SignalType_Geological;", "Count": 2}]},
                                        "https://eddn.edcd.io/schemas/fssbodysignals/1"))
        (b,) = planner.system_bodies(self.conn, "Near")
        self.assertEqual((b["source"], b["subtype"], b["geo"]), ("eddn", "Water world", 2))
        eddn._anchor["at"] = 0


class FakeEdsm:
    def __init__(self):
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if "bodies" in url:
            return json.dumps({"id64": 22, "name": "Dest", "bodies": [
                {"bodyId": 0, "name": "Dest A", "type": "Star", "subType": "K (Yellow-Orange) Star", "distanceToArrival": 0},
                {"bodyId": 1, "name": "Dest 1", "type": "Planet", "subType": "High metal content world", "distanceToArrival": 300, "isLandable": True,
                 "gravity": 0.9, "surfaceTemperature": 350, "radius": 3200, "atmosphereType": "No atmosphere", "volcanismType": "Minor Silicate Magma",
                 "terraformingState": "Not terraformable", "rings": [{"type": "Metallic"}]}]}).encode()
        if "sphere" in url:
            return json.dumps([{"name": "Home", "coords": {"x": 0, "y": 0, "z": 0}, "id64": 1, "information": {"population": 0}},
                               {"name": "Dest", "coords": {"x": 4, "y": 0, "z": 0}, "id64": 22, "information": {}}]).encode()
        return json.dumps({"name": "Home", "coords": {"x": 0, "y": 0, "z": 0}}).encode()


class TestEdsm(Base):
    def test_fetch_fills_gaps_and_is_cached(self):
        op = FakeEdsm()
        client = edsm.EdsmClient("t", opener=op)
        client.system = lambda conn, name, **k: edsm.EdsmClient.system(client, conn, name, sleep=lambda s: None, **k)
        r = planner.plan(self.conn, "Home", 10, "mining", client, fetch=5)
        self.assertEqual([x["system"] for x in r["results"]], ["Dest"])
        self.assertTrue(r["edsm"])
        n = len(op.urls)
        self.assertEqual(n, 3)                                          # the start, the neighbourhood, one system's bodies
        planner.plan(self.conn, "Home", 10, "mining", client, fetch=5)   # again: everything comes from the cache
        self.assertEqual(len(op.urls), n)
        (b,) = [x for x in planner.system_bodies(self.conn, "Dest") if x["kind"] == "planet"]
        self.assertEqual((b["source"], b["atmosphere"], json.loads(b["rings"]), b["volcanism"]), ("edsm", 0, ["Metallic"], 1))
        self.assertGreater(r["results"][0]["scores"]["mining"], 20)


if __name__ == "__main__":
    unittest.main()
