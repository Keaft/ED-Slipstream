"""The EDMC plugin glue (load.py), driven with fake EDMC objects."""
import importlib.util
import json
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def load_plugin():
    spec = importlib.util.spec_from_file_location("ed_logbook_plugin", ROOT / "load.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.jd = t / "journals"
        self.jd.mkdir()
        (self.jd / "Journal.2026-01-01T000000.01.log").write_text(
            '{"timestamp":"2026-01-01T00:00:00Z","event":"Commander","Name":"Tester","FID":"F1"}\n'
            '{"timestamp":"2026-01-01T00:00:01Z","event":"LoadGame","Commander":"Tester","Ship":"sidewinder","ShipID":1,"Credits":1000}\n')
        from edslipstream import config
        self.patches = [mock.patch.object(config, "data_dir", lambda: t),
                        mock.patch.object(config, "load_config", lambda: {"port": 18999, "host": "127.0.0.1", "journal_dir": str(self.jd)}),
                        mock.patch.object(config, "save_config", lambda c: None)]
        for p in self.patches:
            p.start()
        self.m = load_plugin()

    def tearDown(self):
        self.m.plugin_stop()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:18999{path}", timeout=5) as r:
            return json.loads(r.read())

    def test_start_serve_stop(self):
        self.assertEqual(self.m.plugin_start3(str(ROOT)), "ED Slipstream")
        self.assertIsNotNone(self.m.url())
        for _ in range(50):
            if self.get("/api/about").get("cmdr") or True:
                break
        info = self.get("/api/about")
        self.assertEqual(info["mode"], "plugin")
        self.m.journal_entry("Tester", False, "Sol", None, {"event": "FSDJump"}, {})
        self.m.plugin_stop()
        self.assertIsNone(self.m.url())
        with self.assertRaises(OSError):
            self.get("/api/about")

    def test_carrier_reading(self):
        self.m.plugin_start3(str(ROOT))
        time.sleep(1)
        self.m.journal_entry("Tester", False, "Sol", None, {"event": "Location"}, {})
        data = {"name": {"callsign": "A1B-C2D", "vanityName": "4D59204341"}, "balance": 5_000_000,
                "fuel": "300", "state": "normalOperation", "capacity": {"shipPacks": 0}}
        self.m.capi_fleetcarrier(data)
        self.assertTrue(self.get("/api/about")["carrier_reading"])

    def test_bad_data_is_ignored(self):
        self.m.plugin_start3(str(ROOT))
        self.m.journal_entry("Tester", False, None, None, {}, {})
        self.m.capi_fleetcarrier({"unrelated": 1})
        self.m.capi_fleetcarrier(None)
        self.assertIsNone(self.get("/api/about")["carrier_reading"])

    def test_port_in_use(self):
        import socket
        s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", 18999)); s.listen(1)
        try:
            self.m.plugin_start3(str(ROOT))
            self.assertIsNone(self.m.url())
            self.m.journal_entry("Tester", False, None, None, {}, {})
            self.m.capi_fleetcarrier({"a": 1})
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
