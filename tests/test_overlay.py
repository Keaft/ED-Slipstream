import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import db, overlay, overlaystate  # noqa: E402
from edslipstream.journal import Ingestor  # noqa: E402
from edslipstream.overlaystate import OverlayState, build_lines, clean  # noqa: E402
from edslipstream.server import App, serve  # noqa: E402
from tests.test_core import Base  # noqa: E402


ALL = {"pad": True, "bounty": True, "kill": True, "missionkill": True, "session": True, "mission": True, "massacre": True,
       "rate": True, "rate_always": True, "rate_popup": False}


class TestSettings(unittest.TestCase):
    def test_clean_forces_valid_values(self):
        c = clean({"mode": "evil", "frame": {"x": -5, "y": 99999, "w": 5, "h": 99999},
                   "groups": {"g1": {"name": "  ", "scale": 50, "opacity": 0, "fx": 2, "fy": 0.5,
                                     "items": [{"w": "pad", "mode": "popup"}, {"w": "zzz", "mode": "always"}, {"w": "scan", "mode": "always"},
                                               {"w": "scan", "mode": "popup"}, {"w": "rate", "mode": "with"}, "junk"]},
                              "x1": {}, "g2": {"fx": 0.3, "items": []}},
                   "app_x": "no"})
        self.assertEqual((c["mode"], c["frame"]), ("off", {"x": 0, "y": 20000, "w": 160, "h": 4000}))
        g = c["groups"]["g1"]
        self.assertEqual((g["scale"], g["opacity"], g["fx"], g["fy"], g["name"]), (3.0, 0.1, 1.0, 0.5, "Group 1"))
        self.assertEqual(g["items"], [{"w": "pad", "mode": "always"},       # popup is not a pad mode
                                      {"w": "scan", "mode": "popup"},        # nor is always a scan mode; a widget is in a group once
                                      {"w": "rate", "mode": "with"}])        # (zzz and junk are dropped)
        self.assertEqual((c["groups"]["g2"]["fx"], c["groups"]["g2"]["fy"]), (None, None))      # a position is both or neither
        self.assertEqual(list(c["groups"]), ["g1", "g2"])                    # x1 is not a group id
        self.assertIsNone(c["app_x"])
        self.assertEqual(clean(None)["mode"], "off")

    def test_style_and_screen(self):
        st = OverlayState()
        st.update({"style": "unmanaged", "screen": [4920, 1920]})
        self.assertEqual((st.cfg["style"], st.screen), ("unmanaged", [4920, 1920]))
        st.update({"style": "bogus"})
        self.assertEqual(st.cfg["style"], "unmanaged")
        self.assertEqual(clean({"style": "bogus"})["style"], "normal")

    def test_update_saves_and_reset(self):
        saved = []
        st = OverlayState(None, saved.append)
        st.update({"mode": "both", "frame": {"x": 300}, "groups": {"g1": {"items": [{"w": "pad", "mode": "always"}]}}})
        self.assertEqual((st.cfg["mode"], st.cfg["frame"]["x"], st.cfg["groups"]["g1"]["items"]), ("both", 300, [{"w": "pad", "mode": "always"}]))
        st.update({"app_x": 10, "app_y": 20})
        st.update({"reset_position": True})
        self.assertEqual((st.cfg["frame"]["x"], st.cfg["app_x"]), (40, None))
        self.assertEqual(len(saved), 3)
        st.update({"moving": True})
        self.assertTrue(st.moving)
        st.update({"preview": True})
        self.assertTrue(st.snapshot(None, None, False)["preview"])
        st.update({"preview": False})
        self.assertFalse(st.snapshot(None, None, False)["preview"])


class TestLines(unittest.TestCase):
    show = ALL

    def test_bounty_and_kill_expire(self):
        st = OverlayState()
        st.listener(None, "K", {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Bounty": 120000,
                                "Faction": "Pirates"}, "")
        st.listener(None, "K", {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 1, "Bounty": 5}, "")   # not scanned yet
        st.listener(None, "K", {"event": "Bounty", "TotalReward": 45000, "VictimFaction": "Pirates"}, "")
        t, k = st.target, st.kill
        now = t["at"] + 1
        texts = [l["text"] for l in build_lines(None, t, k, None, self.show, now)]
        self.assertEqual(texts, ["Bounty 120,000 cr · Pirates", "+45,000 cr · Pirates · pending"])
        self.assertEqual([l["kind"] for l in build_lines(None, t, k, None, self.show, t["at"] + 30)], ["bounty"])
        self.assertEqual(build_lines(None, t, k, None, self.show, t["at"] + 100), [])
        st.listener(None, "K", {"event": "ShipTargeted", "TargetLocked": False}, "")
        self.assertEqual(st.target, {})

    def test_zero_bounty_not_shown_and_toggles(self):
        t = {"at": 100, "bounty": 0, "faction": "X"}
        self.assertEqual(build_lines(None, t, {}, None, self.show, 101), [])
        t["bounty"] = 10
        self.assertEqual(build_lines(None, t, {}, None, dict(self.show, bounty=False), 101), [])

    def test_pad_session_and_move_hint(self):
        sess = {"total": 1245000, "kills": 14, "pending": {"vouchers": 1245000}, "per_hour": 1_100_000, "potential_per_hour": 3_400_000}
        lines = build_lines({"pad": 11, "station": "Jolliet"}, {}, {}, sess, self.show, 0)
        self.assertEqual([l["text"] for l in lines], ["Pad 11", "Pending 1,245,000 cr · 14 kills", "≈ 3.4M/hr if handed in (1.1M banked)"])
        self.assertEqual(build_lines(None, {}, {}, None, self.show, 0, moving=True)[0]["kind"], "move")
        none_pending = dict(sess, pending={"vouchers": 0}, potential_per_hour=0)
        self.assertEqual([l["text"] for l in build_lines(None, {}, {}, none_pending, self.show, 0)], ["14 kills · nothing pending"])
        died = build_lines(None, {}, {}, dict(sess, died_now=True), self.show, 0)
        self.assertEqual(died[0]["text"], "Died with 1,245,000 cr not handed in")
        m = {"open": 2, "ready": 1, "done_value": 4_300_000, "total_value": 7_000_000, "ready_value": 1_800_000, "percent": 61}
        ml = build_lines(None, {}, {}, None, self.show, 0, mission=m)
        self.assertEqual(ml[0]["text"], "Missions 61% · ≈ 4.3M of 7.0M · 1 ready (1.8M)")
        k = dict(m, kills_total=90, kills_left=28, kills_done=62, targets=1)
        self.assertEqual(build_lines(None, {}, {}, None, self.show, 0, mission=k)[0]["text"],
                         "Missions 61% · 62/90 kills · 28 to go · ≈ 4.3M of 7.0M · 1 ready (1.8M)")
        self.assertIn("40 kills to go across 2 targets", build_lines(None, {}, {}, None, self.show, 0, mission=dict(k, kills_left=40, targets=2))[0]["text"])
        self.assertIn("all 90 kills done", build_lines(None, {}, {}, None, self.show, 0, mission=dict(k, kills_left=0, kills_done=90))[0]["text"])
        self.assertEqual(build_lines(None, {}, {}, None, dict(self.show, mission=False), 0, mission=m), [])
        self.assertEqual(len(build_lines(None, {}, {}, None, self.show, 0, preview=True)), 23)


class TestSnapshot(Base):
    def test_snapshot_from_the_database(self):
        c = self.conn
        c.execute("INSERT OR REPLACE INTO state(cmdr,key,value,ts) VALUES('Jameson','docking',?,?)",
                  (json.dumps({"pad": 7, "station": "Nobleport"}), overlaystate.queries.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")))
        c.commit()
        snap = OverlayState().snapshot(c, "Jameson", True)
        self.assertEqual(snap["lines"][0]["text"], "Pad 7")
        self.assertIsNone(snap["diagram"])          # an outpost has no picture
        self.assertEqual(OverlayState().snapshot(c, "Jameson", False)["lines"], [])        # not the commander playing now
        s = overlaystate.queries.session_bounties(c, "Jameson")
        self.assertTrue(s is None or s["kills"] >= 0)


class TestRoutes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "j").mkdir()
        db.init(root / "db.sqlite")
        database = db.Database(root / "db.sqlite")
        self.state = OverlayState()
        self.httpd = serve(App(database, Ingestor(database, root / "j"), None, self.state), "127.0.0.1", 0)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def post(self, body, headers=None):
        h = {"Content-Type": "application/json", "X-EDLB": "1"}
        h.update(headers or {})
        req = urllib.request.Request(self.base + "/api/settings/overlay", data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, {}

    def test_cached_answers_follow_settings_changes(self):
        def get(path):
            with urllib.request.urlopen(self.base + path) as r:
                return json.loads(r.read())
        def post(path, body):
            req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "X-EDLB": "1"}, method="POST")
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read())
        v0 = get("/api/version")["version"]
        a = get("/api/live")
        self.assertEqual(get("/api/live"), a)                       # the second answer is the first, kept
        self.assertEqual(post("/api/settings/rate", {"scope": "session"})["scope"], "session")
        self.assertGreater(get("/api/version")["version"], v0)      # pages notice a setting changed
        s = (get("/api/live").get("income") or {}).get("session") or {}
        if s:
            self.assertEqual(s["scope"], "session")                  # and the kept answer was not served

    def test_track_a_trade(self):
        def track(body, headers=None):
            h = {"Content-Type": "application/json", "X-EDLB": "1"}
            h.update(headers or {})
            req = urllib.request.Request(self.base + "/api/trade/track", data=json.dumps(body).encode(), headers=h, method="POST")
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, {}
        t = {"commodity": "Gold", "from_station": "A", "from_system": "S", "to_station": "B", "to_system": "T", "units": 10, "buy": 5, "sell": 9}
        self.assertEqual(track({"track": t}, {"X-EDLB": "0"})[0], 403)
        code, d = track({"track": t})
        self.assertEqual((code, d["track"]["to_station"], d["track"]["units"]), (200, "B", 10))
        with urllib.request.urlopen(self.base + "/api/trade/track") as r:
            self.assertEqual(json.loads(r.read())["track"]["commodity"], "Gold")
        self.assertEqual(track({"track": {"commodity": "Gold"}})[0], 400)
        self.assertIsNone(track({"clear": True, "track": t})[1]["track"])

    def test_post_and_get(self):
        self.assertEqual(self.post({"mode": "game", "frame": {"x": 12, "y": 34}})[0], 200)
        with urllib.request.urlopen(self.base + "/api/overlay") as r:
            d = json.loads(r.read())
        self.assertEqual((d["settings"]["mode"], d["settings"]["frame"]["x"], d["settings"]["frame"]["y"]), ("game", 12, 34))
        self.assertEqual(self.post({"mode": "off"}, {"X-EDLB": "0"})[0], 403)
        self.assertEqual(self.post({"mode": "off"}, {"Host": "evil.example"})[0], 403)
        self.assertEqual(self.state.cfg["mode"], "game")


class TestAlwaysAndAnchor(unittest.TestCase):
    def test_always_shows_an_idle_line_and_anchor_is_validated(self):
        show = ALL
        self.assertEqual(build_lines(None, {}, {}, None, show, 0), [])
        self.assertEqual(build_lines(None, {}, {}, None, show, 0, always=True)[0]["kind"], "idle")
        self.assertEqual(clean({"anchor": "bogus"})["anchor"], "game")
        self.assertEqual(clean({"anchor": "screen", "always": True, "style": "notification"})["style"], "notification")
        st = OverlayState()
        st.update({"always": True})
        self.assertTrue(st.cfg["always"])
        self.assertEqual(st.snapshot(None, None, False)["lines"][0]["kind"], "idle")


class TestGameWindow(unittest.TestCase):
    def test_finds_an_x11_window_by_title(self):
        import ctypes, os, shutil, subprocess, textwrap
        if not shutil.which("xvfb-run"):
            self.skipTest("no Xvfb")
        code = textwrap.dedent("""
            import ctypes, sys
            sys.path.insert(0, %r)
            x = ctypes.CDLL("libX11.so.6"); x.XOpenDisplay.restype = ctypes.c_void_p; x.XDefaultRootWindow.restype = ctypes.c_ulong
            x.XCreateSimpleWindow.restype = ctypes.c_ulong
            d = ctypes.c_void_p(x.XOpenDisplay(None)); r = x.XDefaultRootWindow(d)
            w = x.XCreateSimpleWindow(d, ctypes.c_ulong(r), 300, 200, 1280, 720, 0, 0, 0)
            x.XStoreName(d, ctypes.c_ulong(w), b"Elite - Dangerous (CLIENT)"); x.XMapWindow(d, ctypes.c_ulong(w)); x.XFlush(d)
            from edslipstream import gamewindow
            g = gamewindow.find(); print(g["x"], g["y"], g["w"], g["h"], gamewindow.find("zzz"))
        """) % str(Path(__file__).resolve().parents[1])
        out = subprocess.run(["xvfb-run", "-a", sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.strip(), "300 200 1280 720 None", out.stderr)
        # the overlay asks through a separate process, so run exactly that
        script = "import subprocess,sys,json;" + ("p=subprocess.run([sys.executable,'-m','edslipstream.gamewindow'],capture_output=True,text=True,"
                                                  "env=dict(__import__('os').environ,PYTHONPATH=%r));print(p.returncode,p.stdout.strip()[:60])" % str(Path(__file__).resolve().parents[1]))
        out2 = subprocess.run(["xvfb-run", "-a", sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(out2.stdout.strip(), "0 null", out2.stderr)


class TestWindow(unittest.TestCase):
    def test_layout(self):
        w, h, items = overlay.layout([{"text": "abcd", "tone": "good"}, {"text": "ab", "tone": "warn"}], 1.0, lambda t: len(t) * 10)
        self.assertEqual(w, 140)                    # the 120px minimum + padding
        self.assertEqual(len(items), 2)
        self.assertGreater(items[1][0], items[0][0])
        self.assertEqual(items[0][2], overlay.TONES["good"])

    def fake_tk(self):
        tk = mock.MagicMock()
        tk.made = []

        def toplevel(*a, **k):
            m = mock.MagicMock()
            m.winfo_x.return_value, m.winfo_y.return_value = 0, 0
            m.winfo_rootx.return_value, m.winfo_rooty.return_value = 0, 0
            tk.made.append(m)
            return m
        tk.Toplevel.side_effect = toplevel
        tk.Tk.side_effect = toplevel
        tk.font.Font.return_value.measure.side_effect = lambda t: len(t) * 8
        return tk

    def snap(self, **over):
        s = {"settings": {"mode": "game", "style": "normal", "frame": {"x": 10, "y": 20, "w": 360, "h": 520}},
             "moving": False,
             "panels": [{"id": "g:g1", "label": "Default", "target": "groups", "key": "g1", "members": ["scan"],
                         "place": {"fx": None, "fy": None, "scale": 1, "opacity": .8},
                         "lines": [{"text": "Jane · Anaconda", "tone": "warn"}, {"text": "Bounty 5 cr", "tone": "warn"}], "diagram": None},
                        {"id": "g:g2", "label": "Popups", "target": "groups", "key": "g2", "members": ["kill"],
                         "place": {"fx": 1.0, "fy": 0.0, "scale": 1, "opacity": .5},
                         "lines": [{"text": "+5 cr", "tone": "good"}], "diagram": None}]}
        s.update(over)
        return s

    def make(self, snap):
        tk = self.fake_tk()
        o = overlay.Overlay(1, tk_module=tk, fetch=lambda: snap)
        o._post = mock.Mock()
        return tk, o

    def test_everything_is_drawn_on_one_window_the_size_of_the_frame(self):
        snap = self.snap()
        with mock.patch.object(overlay, "click_through") as ct, mock.patch.object(overlay, "shape_window") as shape, \
                mock.patch.object(overlay.subprocess, "Popen") as popen:
            tk, o = self.make(snap)
            popen.return_value.poll.return_value = 0
            popen.return_value.returncode = 0
            popen.return_value.stdout.read.return_value = json.dumps({"title": "Elite", "x": 100, "y": 50, "w": 1280, "h": 720, "states": []})
            o.tick(); o.tick()
            self.assertEqual(o.origin, (100, 50))
            sf = o.surface
            self.assertEqual(len(tk.made), 2)                          # the hidden controller and ONE overlay window, however many blocks
            sf.root.geometry.assert_called_with("360x520+110+70")      # game 100,50 + frame 10,20
            sf.root.attributes.assert_any_call("-alpha", 0.8)         # as solid as its most solid block
            ct.assert_called_once_with(sf.root, True)
            if sys.platform.startswith("linux"):
                rects = shape.call_args[0][1]                         # only the two blocks are visible
                self.assertEqual(len(rects), 2)
                kw = o.sizes["g:g2"][0]
                self.assertEqual(rects[1][:2], (360 - kw, 0))         # the second sits against the top-right of the frame
            self.assertEqual(o.placed["g:g1"], (0, 0))
            n = sf.root.geometry.call_count
            o.tick(); o.tick()
            self.assertEqual(sf.root.geometry.call_count, n)           # nothing changed: the window system is not asked again
            snap["settings"]["mode"] = "app"
            o.tick()
            sf.root.withdraw.assert_called()
            o.fetch = mock.Mock(side_effect=urllib.error.URLError("down"))
            for _ in range(overlay.GIVE_UP_AFTER):
                o.tick()
            o.root.destroy.assert_called_once()

    def test_arranging_shows_the_frame_and_dragging_saves_a_position(self):
        snap = self.snap(moving=True)
        with mock.patch.object(overlay, "click_through") as ct, mock.patch.object(overlay, "shape_window"), mock.patch.object(overlay.subprocess, "Popen"):
            tk, o = self.make(snap)
            o.game_origin = lambda cfg: (0, 0)
            o.tick()
            sf = o.surface
            sf.root.deiconify.assert_called()
            ct.assert_any_call(sf.root, False)                           # arranging: the window takes the mouse
            gw, gh = o.sizes["g:g1"]
            geoms = sf.root.geometry.call_count
            # drag the first block to the bottom-left corner of the frame: only a redraw, the window is not touched
            o.press(mock.Mock(x_root=15, y_root=25, x=5, y=5))
            o.motion(mock.Mock(x_root=25, y_root=0, x=5, y=520 - gh + 5))
            o.release(mock.Mock())
            self.assertEqual(sf.root.geometry.call_count, geoms)
            self.assertEqual(o._post.call_args[0][0], {"groups": {"g1": {"fx": 0.0, "fy": 1.0}}})
            self.assertEqual(o.placed["g:g1"], (0, 520 - gh))
            # drag the frame itself by an empty part
            o.press(mock.Mock(x_root=50, y_root=50, x=180, y=250))
            o.motion(mock.Mock(x_root=250, y_root=150, x=0, y=0))
            o.release(mock.Mock())
            frame = o._post.call_args[0][0]["frame"]
            self.assertEqual((frame["x"], frame["y"], frame["w"], frame["h"]), (200, 100, 360, 520))
            # and resize it with the corner
            o.press(mock.Mock(x_root=0, y_root=0, x=355, y=515))
            o.motion(mock.Mock(x_root=0, y_root=0, x=500, y=600))
            o.release(mock.Mock())
            frame = o._post.call_args[0][0]["frame"]
            self.assertEqual((frame["w"], frame["h"]), (500, 600))

    def test_dimming_for_blocks_less_solid_than_the_top_one(self):
        self.assertEqual(overlay.dim("#ffffff", 0.5), "#808080")
        self.assertEqual(overlay.dim("#ffffff", 1.0), "#ffffff")

    def test_pure_placement(self):
        frame = {"x": 0, "y": 0, "w": 300, "h": 200}
        items = [{"id": "a", "w": 100, "h": 30, "fx": None, "fy": None}, {"id": "b", "w": 100, "h": 40, "fx": None, "fy": None},
                 {"id": "c", "w": 100, "h": 50, "fx": 1.0, "fy": 1.0}]
        got = overlay.place(frame, items)
        self.assertEqual(got, {"a": (0, 0), "b": (0, 30 + overlay.GAP), "c": (200, 150)})
        self.assertEqual(overlay.fraction(frame, (100, 50), (200, 150)), (1.0, 1.0))
        self.assertEqual(overlay.fraction(frame, (400, 50), (5, 5)), (0.0, 0.033))      # wider than the frame: no room sideways


if __name__ == "__main__":
    unittest.main()


class TestWrap(unittest.TestCase):
    def test_wrap_keeps_lines_narrow_and_tall(self):
        from edslipstream.overlay import layout, wrap
        tw = lambda t: len(t) * 8
        rows = wrap("   LDS 2314 State Group  0/30 · +10 free", tw, 200)
        self.assertTrue(all(tw(r) <= 200 for r in rows))
        self.assertGreater(len(rows), 1)
        self.assertTrue(all(r.startswith("   ") for r in rows))
        self.assertTrue(rows[1].startswith("     "))                         # follow-on lines are indented a little more
        w, h, items = layout([{"text": "Massacre · Keian Gu Drug Empire 0/30 · 30 to go · 72.3M"}], 1.0, tw, None, 240)
        self.assertLessEqual(w, 240 + 4)
        self.assertGreater(len(items), 1)
        self.assertEqual(wrap("short", tw, 500), ["short"])
        self.assertEqual(wrap("unbreakableunbreakableunbreakable", tw, 40), ["unbreakableunbreakableunbreakable"])


class TestColumns(unittest.TestCase):
    def test_columns_align_and_clip(self):
        tw = lambda t: len(t) * 10
        lines = [{"text": "x", "tone": "info", "cols": ["Ellis Union", "40/90", "◀"]},
                 {"text": "x", "tone": "warn", "cols": ["A very long faction name indeed", "5/9", "-3"]}]
        w, h, items = overlay.layout(lines, 1.0, tw, None, 260)
        self.assertLessEqual(w, 260)
        names = [i for i in items if i[3] == 10]
        self.assertTrue(names[1][1].endswith("…"))
        counts = {i[1]: i[3] + tw(i[1]) for i in items if "/" in i[1]}
        self.assertEqual(len(set(counts.values())), 1)            # right edges line up


class TestPopups(unittest.TestCase):
    show = ALL
    sess = {"total": 1, "kills": 3, "pending": {"vouchers": 5}, "per_hour": 1_000_000, "potential_per_hour": 3_400_000}

    def scan(self, st):
        st.listener(None, "K", {"event": "ShipTargeted", "TargetLocked": True, "ScanStage": 3, "Bounty": 120000, "Faction": "Pirates",
                                "PilotName_Localised": "Jane Example", "Ship": "anaconda", "Ship_Localised": "Anaconda"}, "")

    def test_scan_popup_names_pilot_and_ship(self):
        st = OverlayState(); self.scan(st)
        lines = build_lines(None, st.target, {}, None, self.show, st.target["at"] + 1)
        self.assertEqual([l["text"] for l in lines], ["Jane Example · Anaconda", "Bounty 120,000 cr · Pirates"])

    def test_killing_the_scanned_pilot(self):
        st = OverlayState(); self.scan(st)
        st.listener(None, "K", {"event": "Bounty", "Target": "anaconda", "TotalReward": 118000, "VictimFaction": "Pirates"}, "")
        self.assertEqual(st.target, {})
        texts = [l["text"] for l in build_lines(None, {}, st.kill, None, self.show, st.kill["at"] + 1)]
        self.assertEqual(texts, ["Killed Jane Example · Anaconda", "Bounty 118,000 cr acquired · pending"])

    def test_other_ship_is_an_ordinary_kill(self):
        st = OverlayState(); self.scan(st)
        st.listener(None, "K", {"event": "Bounty", "Target": "python", "TotalReward": 5000, "VictimFaction": "Pirates"}, "")
        self.assertNotIn("scanned", st.kill)

    def test_rate_is_an_optional_append_or_always_on(self):
        st = OverlayState(); self.scan(st)
        self.assertEqual(overlaystate.union_modes(overlaystate.clean({}))["rate"], "with")      # appended to popups by default
        on = build_lines(None, st.target, {}, self.sess, self.show, st.target["at"] + 1)
        self.assertTrue(on[1]["text"].endswith("· ≈ 3.4M/hr"))
        off = build_lines(None, st.target, {}, self.sess, dict(self.show, rate=False, rate_always=False), st.target["at"] + 1)
        self.assertEqual(off[1]["text"], "Bounty 120,000 cr · Pirates")
        self.assertFalse([l for l in off if l["kind"] == "estimate"])
        self.assertTrue([l for l in build_lines(None, {}, {}, self.sess, self.show, 0) if l["kind"] == "estimate"])

    def test_mission_kill_popup(self):
        credit = {"target": "Pirates", "missions": [{"giver": "Ellis Union", "n": 2, "of": 3, "done": 9, "need": 15, "full": False},
                                                    {"giver": "Dobro", "n": 1, "of": 1, "done": 10, "need": 10, "full": True}]}
        lines = build_lines(None, {}, {}, None, self.show, 0, credit=credit)
        self.assertEqual([l["text"] for l in lines], ["Mission kill · Pirates", "   Ellis Union #2/3  9/15  6 to go", "   Dobro #1  10/10  ✓ full"])


class TestWidgets(Base):
    def test_migration_from_the_old_settings(self):
        c = clean({"mode": "game", "x": 70, "y": 80, "scale": 1.5, "opacity": 0.5,
                   "show": {"pad": False, "bounty": True, "kill": True, "session": True, "mission": False, "massacre": True,
                            "rate": False, "rate_always": True}})
        w = overlaystate.union_modes(c)
        self.assertEqual((c["frame"]["x"], c["frame"]["y"]), (70, 80))
        self.assertEqual((w.get("pad"), w.get("missions"), w.get("missionkill")), (None, None, None))      # the ones that were off are in no group
        self.assertEqual((w["scan"], w["rate"]), ("popup", "always"))
        self.assertEqual(list(c["groups"]), ["g1"])
        self.assertNotIn("show", c)

    def test_samples_show_every_widget_that_is_on(self):
        st = OverlayState({"widgets": {"kill": {"mode": "off"}}})
        st.update({"moving": True})
        snap = st.snapshot(self.conn, "Jameson", True)
        ids = list(dict.fromkeys(l["w"] for l in snap["lines"]))
        self.assertEqual(ids, ["pad", "scan", "missionkill", "session", "rate", "missions", "massacre", "trade", "cargo", "cargomission"])      # kill is off
        self.assertEqual(len(snap["panels"]), 1)                                                                # all in the Default group
        self.assertTrue(snap["samples"] and snap["diagram"])
        self.assertTrue(all(p["lines"] or p["diagram"] for p in snap["panels"]))

    def test_session_popup_only_after_something_happens(self):
        st = OverlayState({"widgets": {"session": {"mode": "popup"}}})
        always = OverlayState({"widgets": {"session": {"mode": "always"}}})
        st.kill = always.kill = {"cmdr": "Jameson", "at": 1000.0, "reward": 5, "victim": "X"}
        quiet = lambda s, now=2000.0: {l["w"] for l in s.snapshot(self.conn, "Jameson", True, now=now)["lines"]}
        self.assertNotIn("session", quiet(st))
        self.assertIn("session", quiet(always))
        self.assertIn("session", quiet(st, 1005.0))

    def test_one_widget_in_two_groups_each_with_its_own_mode(self):
        st = OverlayState({"groups": {"g1": {"items": [{"w": "session", "mode": "always"}]}, "g2": {"items": [{"w": "session", "mode": "popup"}]}}})
        st.kill = {"cmdr": "Jameson", "at": 1000.0, "reward": 5, "victim": "X"}
        ids = lambda now: [p["id"] for p in st.snapshot(self.conn, "Jameson", True, now=now)["panels"]]
        self.assertEqual(ids(2000.0), ["g:g1"])                  # quiet: only the always-on group
        self.assertEqual(ids(1005.0), ["g:g1", "g:g2"])          # just after a kill the popup one shows too

    def test_how_long_a_popup_stays_is_per_item(self):
        tgt = {"cmdr": "Jameson", "at": 1000.0, "bounty": 5000, "faction": "X", "name": "Jane", "ship": "Anaconda"}
        quick, slow, usual = (OverlayState({"groups": {"g1": {"items": [{"w": "scan", "mode": "popup"} | extra]}}}) for extra in ({"secs": 5}, {"secs": 100}, {}))
        for st in (quick, slow, usual):
            st.target = dict(tgt)
        shown = lambda st, now: bool(st.snapshot(self.conn, "Jameson", True, now=now)["panels"])
        self.assertEqual([shown(quick, 1003.0), shown(quick, 1010.0)], [True, False])
        self.assertEqual([shown(slow, 1060.0), shown(slow, 1101.0)], [True, False])
        self.assertEqual([shown(usual, 1040.0), shown(usual, 1050.0)], [True, False])          # the usual 45 s
        c = clean({"groups": {"g1": {"items": [{"w": "scan", "mode": "popup", "secs": 99999}, {"w": "pad", "mode": "always", "secs": 9}]}}})
        self.assertEqual(c["groups"]["g1"]["items"], [{"w": "scan", "mode": "popup", "secs": 600}, {"w": "pad", "mode": "always"}])      # clamped; not for the pad

    def test_rate_modes(self):
        sess = {"total": 1, "kills": 3, "pending": {"vouchers": 5}, "per_hour": 1_000_000, "potential_per_hour": 3_400_000}
        tgt = {"at": 100, "bounty": 10, "faction": "X"}
        for mode, own, appended in (("with", False, True), ("always", True, False), ("off", False, False)):
            show = overlaystate.flags_from_modes({"scan": "popup"} | ({"rate": mode} if mode != "off" else {}))
            ls = build_lines(None, tgt, {}, sess, show, 101)
            self.assertEqual(any(l["w"] == "rate" for l in ls), own, mode)
            self.assertEqual(ls[0]["text"].endswith("/hr"), appended, mode)
        show = overlaystate.flags_from_modes({"scan": "popup", "rate": "popup"})
        self.assertFalse([l for l in build_lines(None, {}, {}, sess, show, 0, recent=False) if l["w"] == "rate"])
        self.assertTrue([l for l in build_lines(None, {}, {}, sess, show, 0, recent=True) if l["w"] == "rate"])

    def test_layout_reset_and_positions(self):
        st = OverlayState()
        st.update({"groups": {"g1": {"fx": 0.9, "fy": 0.1}}})
        self.assertEqual((st.cfg["groups"]["g1"]["fx"], st.cfg["groups"]["g1"]["fy"]), (0.9, 0.1))
        st.update({"reset_layout": True})
        self.assertIsNone(st.cfg["groups"]["g1"]["fx"])


class TestExamples(Base):
    def test_examples_come_from_the_journal_and_say_so(self):
        self.conn.execute("INSERT INTO event_log(cmdr, ts, event, data) VALUES('Jameson','2026-11-29T20:00:00Z','Bounty',?)",
                          (json.dumps({"timestamp": "2026-11-29T20:00:00Z", "event": "Bounty", "Target": "python", "TotalReward": 77000,
                                       "VictimFaction": "Some Pirates"}),))
        st = OverlayState()
        st.update({"moving": True})
        snap = st.snapshot(self.conn, "Jameson", True)
        by = {}
        for l in snap["lines"]:
            by.setdefault(l["w"], []).append(l["text"])
        for k, ls in by.items():
            self.assertTrue(ls[0].startswith("EXAMPLE ("), (k, ls))          # every widget's example is marked
        self.assertIn("+77,000 cr · Some Pirates · pending", by["kill"])                      # the real latest kill, not a made-up one
        self.assertIn("EXAMPLE (your journal): Kill: reward collected", by["kill"])
        self.assertIn("EXAMPLE (made up): Scan: pilot, ship and bounty", by["scan"])        # the demo has no scan: made up, and said so

    def test_without_a_commander_everything_is_made_up(self):
        st = OverlayState()
        st.update({"preview": True})
        snap = st.snapshot(None, None, False)
        firsts = [l["text"] for l in snap["lines"] if l.get("kind") == "example"]
        self.assertTrue(firsts and all(t.startswith("EXAMPLE (made up)") for t in firsts))


class TestGroups(unittest.TestCase):
    def setup_cfg(self):
        st = OverlayState()
        st.update({"new_group": True})                      # g2 (g1 is the Default group, holding every widget)
        st.update({"groups": {"g1": {"items": [{"w": "session", "mode": "always"}]},
                              "g2": {"name": "Popups", "fx": 0.5, "fy": 0.25, "scale": 1.5, "items": [{"w": "kill", "mode": "popup"}, {"w": "scan", "mode": "popup"}]}}})
        return st

    def test_default_group_holds_everything_and_items_are_edited_per_group(self):
        st = self.setup_cfg()
        self.assertEqual(st.cfg["groups"]["g2"]["name"], "Popups")
        self.assertEqual([i["w"] for i in st.cfg["groups"]["g2"]["items"]], ["kill", "scan"])      # in the order dragged
        self.assertEqual([i["w"] for i in clean({})["groups"]["g1"]["items"]], list(overlaystate.WIDGETS))
        # the same widget in two groups, each with its own mode
        st.update({"groups": {"g2": {"items": [{"w": "session", "mode": "popup"}]}}})
        modes = lambda gid: {i["w"]: i["mode"] for i in st.cfg["groups"][gid]["items"]}
        self.assertEqual((modes("g1")["session"], modes("g2")["session"]), ("always", "popup"))
        st.update({"delete_group": "g2"})
        self.assertEqual(list(st.cfg["groups"]), ["g1"])
        st.update({"delete_group": "g1"})                                     # the last group stays
        self.assertEqual(list(st.cfg["groups"]), ["g1"])

    def test_a_switched_off_group_shows_nothing_and_unions_ignore_it(self):
        st = self.setup_cfg()
        self.assertEqual(overlaystate.union_modes(st.cfg), {"session": "always", "kill": "popup", "scan": "popup"})
        st.update({"groups": {"g2": {"on": False}}})
        self.assertEqual(overlaystate.union_modes(st.cfg), {"session": "always"})
        self.assertFalse(overlaystate.group_panels([{"w": "scan", "text": "a"}], None, st.cfg))

    def test_group_is_one_panel_with_the_groups_place(self):
        st = self.setup_cfg()
        lines = [{"w": "scan", "text": "a", "tone": "info"}, {"w": "kill", "text": "b", "tone": "info"}, {"w": "session", "text": "c", "tone": "info"}]
        panels = overlaystate.group_panels(lines, None, st.cfg)
        self.assertEqual([p["id"] for p in panels], ["g:g1", "g:g2"])
        g = panels[1]
        self.assertEqual([l["text"] for l in g["lines"]], ["b", "a"])          # the order of the items, not of the widgets
        self.assertEqual((g["target"], g["key"], g["place"]["fx"], g["place"]["scale"]), ("groups", "g2", 0.5, 1.5))
        only_kill = overlaystate.group_panels(lines[1:2], None, st.cfg)
        self.assertEqual([l["text"] for l in only_kill[0]["lines"]], ["b"])      # items that have nothing to show are skipped

    def test_examples_rotate_through_items_then_all_together(self):
        st = self.setup_cfg()
        lines = [{"w": "scan", "text": "a", "tone": "info"}, {"w": "kill", "text": "b", "tone": "info"}]
        seen = [[l["text"] for l in overlaystate.group_panels(lines, None, st.cfg, ph)[0]["lines"]] for ph in range(6)]
        self.assertEqual(seen, [["b"], ["a"], ["b", "a"], ["b"], ["a"], ["b", "a"]])

    def test_dragging_a_group_saves_to_the_group(self):
        tk = TestWindow().fake_tk()
        st = self.setup_cfg()
        lines = [{"w": "scan", "text": "a", "tone": "info"}, {"w": "kill", "text": "b", "tone": "info"}]
        snap = {"settings": dict(st.cfg, mode="game"), "moving": True, "panels": overlaystate.group_panels(lines, None, st.cfg)}
        with mock.patch.object(overlay, "click_through"), mock.patch.object(overlay, "shape_window"), mock.patch.object(overlay.subprocess, "Popen"):
            o = overlay.Overlay(1, tk_module=tk, fetch=lambda: snap)
            o._post = mock.Mock()
            o.game_origin = lambda cfg: (0, 0)
            o.tick()
            _, bx, by, _, _ = o.hit[0]
            o.press(mock.Mock(x_root=5, y_root=5, x=bx + 1, y=by + 1))
            o.motion(mock.Mock(x_root=5, y_root=5, x=bx + 21, y=by + 11))
            o.release(mock.Mock())
            body = o._post.call_args[0][0]
            self.assertEqual(list(body), ["groups"])
            self.assertEqual(list(body["groups"]), ["g2"])
