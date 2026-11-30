import unittest

from edslipstream.overlaystate import OverlayState


class RedetectTests(unittest.TestCase):
    def test_counter_and_elf(self):
        st = OverlayState({}, lambda s: None)
        self.assertEqual(st.redetect, 0)
        st.update({"redetect": True})
        st.update({"redetect": True})
        self.assertEqual(st.redetect, 2)
        from edslipstream import xlib
        self.assertFalse(xlib._elf_matches("/nonexistent/lib.so"))


class PadDiagramTests(unittest.TestCase):
    def test_starport_diagram_and_flip(self):
        from edslipstream import padshapes
        d = padshapes.for_station("Coriolis", 23, "Pawelczyk Orbital")
        self.assertEqual(d["size"], 200)
        mine = [s for s in d["shapes"] if s["t"] == "circle" and s.get("fill") == padshapes.MINE]
        self.assertEqual(len(mine), 1)
        f = padshapes.for_station("coriolis", 23, "", flipped=True)
        mine_f = [s for s in f["shapes"] if s["t"] == "circle" and s.get("fill") == padshapes.MINE][0]
        self.assertNotEqual(mine[0]["c"], mine_f["c"])
        self.assertEqual(len([s for s in d["shapes"] if s["t"] == "circle"]), 44 + 2)   # 44 other pads + highlight ring + dot

    def test_carrier_outpost_and_junk(self):
        from edslipstream import padshapes
        self.assertEqual(sum(1 for s in padshapes.for_station("FleetCarrier", 3, "ABC")["shapes"] if s["fill"]), 1)
        self.assertIsNone(padshapes.for_station("Outpost", 3))
        self.assertIsNone(padshapes.for_station("coriolis", "x"))

    def test_snapshot_has_diagram_in_preview_and_layout_reserves_room(self):
        from edslipstream.overlay import layout
        from edslipstream import padshapes
        d = padshapes.for_station("coriolis", 23)
        w, h, items = layout([{"text": "Bounty 1 cr"}], 1.0, lambda t: len(t) * 7, d)
        self.assertGreaterEqual(h, 200 + 20)
        self.assertEqual(items[0][0] > 200, True)
        w2, h2, items2 = layout([], 1.0, lambda t: 0, d)
        self.assertEqual(items2, [])
        self.assertGreaterEqual(h2, 200)


class RotateTests(unittest.TestCase):
    def test_rotation(self):
        from edslipstream import padshapes
        a = padshapes.for_station("coriolis", 23, "")
        b = padshapes.for_station("coriolis", 23, "", rot=90)
        c = padshapes.for_station("coriolis", 23, "", rot=360)
        mine = lambda d: [s for s in d["shapes"] if s["t"] == "circle" and s.get("fill") == padshapes.MINE][0]["c"]
        self.assertNotEqual(mine(a), mine(b))
        self.assertEqual(mine(a), mine(c))
        x, y = mine(a); cx = 100
        self.assertAlmostEqual(mine(b)[0], cx - (y - cx)); self.assertAlmostEqual(mine(b)[1], cx + (x - cx))
