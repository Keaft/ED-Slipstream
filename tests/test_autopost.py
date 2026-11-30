import json
import sys
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edslipstream import autopost, carriercalc, queries  # noqa: E402
from tests.fake_journals import JournalWriter  # noqa: E402
from tests.test_core import Base  # noqa: E402


class FakeDiscord:
    """A webhook endpoint: POST ?wait=true makes message 1, 2...; PATCH edits one (404 once deleted)."""

    def __init__(self):
        self.calls, self.messages, self.deleted, self.limit = [], {}, set(), 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                outer.calls.append((self.command, self.path, body, self.headers.get("User-Agent")))
                code, out = 200, {}
                if outer.limit:
                    outer.limit -= 1
                    code, out = 429, {"message": "rate limited", "retry_after": 0.01}
                elif self.command == "POST":
                    mid = str(len(outer.messages) + 1)
                    outer.messages[mid] = body["content"]
                    out = {"id": mid}
                else:
                    mid = self.path.rsplit("/", 1)[-1]
                    if mid in outer.deleted or mid not in outer.messages:
                        code, out = 404, {"message": "Unknown Message"}
                    else:
                        outer.messages[mid] = body["content"]
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_POST = do_PATCH = _go

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/api/webhooks/1/abc"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TestSpace(unittest.TestCase):
    def test_services_and_tritium(self):
        car = {"capacity": 25000, "crew_space": 6050, "ship_packs": 100, "module_packs": 50, "free_space": 1, "orders": []}
        sp = carriercalc.space(car, None)
        self.assertEqual((sp["services"], sp["tritium"], sp["amount"], sp["source"]), (6200, 1000, 17800, "journal"))
        car["orders"] = [{"kind": "buy", "commodity": "tritium", "qty": 2500}, {"kind": "sell", "commodity": "gold", "qty": 9}]
        self.assertEqual(carriercalc.space(car, None)["tritium"], 2500)         # a bigger order wins
        car["orders"][0]["qty"] = 300
        self.assertEqual(carriercalc.space(car, None)["tritium"], 1000)         # a small one still leaves a full tank
        fr = {"capacity": {"crew": 5000, "shipPacks": 0, "modulePacks": 0, "freeSpace": 9}, "ts": "t"}
        sp = carriercalc.space(car, fr)
        self.assertEqual((sp["source"], sp["amount"]), ("Frontier", 19000))
        self.assertIsNone(carriercalc.space(None, None))

    def test_auto_cargo_and_manual(self):
        sp = {"amount": 18000}
        self.assertEqual(carriercalc.calculate({"cargo": 5000}, sp)["params"]["cargo"], 18000)
        self.assertEqual(carriercalc.calculate({"cargo": 5000, "cargo_auto": False}, sp)["params"]["cargo"], 5000)
        self.assertEqual(carriercalc.calculate({"cargo": 5000}, None)["params"]["cargo"], 5000)     # no reading yet


class TestSuggest(unittest.TestCase):
    P = carriercalc.clean({"system1": "Sol", "system2": "Alpha Centauri"})

    def s(self, state, **where):
        return carriercalc.suggest_state(dict(self.P, state=state), where)

    def test_route(self):
        self.assertEqual(self.s("Pending 1", system="Sol", jump_to="Alpha Centauri", jump_at=5), ("Transit 1 > 2", 5))
        self.assertEqual(self.s("Pending 2", system="Alpha Centauri", jump_to="sol", jump_at=6), ("Transit 2 > 1", 6))
        self.assertEqual(self.s("Start > 1", system="Elsewhere", jump_to="Sol", jump_at=7), ("Start > 1", 7))
        self.assertEqual(self.s("Transit 1 > 2", system="Alpha Centauri"), ("Trade 1", None))
        self.assertEqual(self.s("Transit 2 > 1", system="Sol"), ("Trade 2 > Pending 1", None))
        self.assertEqual(self.s("Start > 1", system="Sol"), ("Initial Load > 1", None))
        self.assertEqual(self.s("Trade 1", system="Alpha Centauri"), ("Trade 1", None))     # stays put
        self.assertEqual(self.s("Trade 1", system="Sol"), ("Pending 1", None))
        self.assertIsNone(self.s("Trade 1", system="Far Away"))
        self.assertIsNone(self.s("Trade 1", system="Sol", jump_to="Far Away"))               # not our route
        self.assertIsNone(carriercalc.suggest_state(self.P, None))


class TestLoadedAndMarket(unittest.TestCase):
    P = carriercalc.clean({"system1": "Sol", "system2": "Alpha Centauri", "state": "Transit 2 > 1", "cargo": 1000,
                           "c1": {"name": "Low Temperature Diamonds", "buy": 100, "sell": 300},
                           "c2": {"name": "Gold", "buy": 10, "sell": 20}})

    def where(self, stock, same=True):
        return {"system": "Sol", "stock": stock, "stock_system": same, "target": 1000}

    def test_loaded_means_pending(self):
        full = self.where({"lowtemperaturediamonds": 960})
        self.assertEqual(carriercalc.suggest_state(self.P, full), ("Pending 1", None))
        self.assertEqual(carriercalc.suggest_state(self.P, self.where({"lowtemperaturediamonds": 400}))[0], "Trade 2 > Pending 1")
        self.assertEqual(carriercalc.suggest_state(self.P, self.where({"lowtemperaturediamonds": 960}, same=False))[0],
                         "Trade 2 > Pending 1")                       # an old reading from elsewhere proves nothing
        p2 = dict(self.P, state="Trade 1")
        w = {"system": "Alpha Centauri", "stock": {"gold": 1000}, "stock_system": True, "target": 1000}
        self.assertEqual(carriercalc.suggest_state(p2, w), ("Pending 2", None))

    def test_actual_prices_replace_the_planned_ones(self):
        r = carriercalc.calculate(self.P)
        a, b = r["commodities"]
        self.assertEqual((a["carrier_sells_at"], a["carrier_buys_at"], a["actual"]), (120.0, 100, False))   # 100 + 10% of 200
        fr = {"ts": "t1", "system": "Sol", "sales": [{"name": "gold", "stock": 5, "price": 12}],
              "purchases": [{"name": "lowtemperaturediamonds", "total": 1000, "outstanding": 40, "price": 99}]}
        act = carriercalc.observe_actual(self.P, fr, None)
        self.assertEqual((act["c2"], act["c1"]), ({"sell": 12}, {"buy": 99}))
        fr2 = {"ts": "t2", "system": "Alpha Centauri", "sales": [{"name": "lowtemperaturediamonds", "price": 125}],
               "purchases": []}
        act = carriercalc.observe_actual(self.P, fr2, act)
        self.assertEqual(act["c1"], {"buy": 99, "sell": 125})                  # both stations' readings are kept
        r2 = carriercalc.calculate(self.P, None, act)
        a2 = r2["commodities"][0]
        self.assertTrue(r2["actual"])
        self.assertEqual((a2["carrier_buys_at"], a2["carrier_sells_at"], a2["carrier_cut"], a2["freighter_cut"]), (99, 125, 26, 174))
        self.assertAlmostEqual(a2["carrier_profit"] + a2["freighter_profit"], a2["profit_unit"] * r2["params"]["cargo"])
        self.assertEqual(carriercalc.calculate(self.P, None, dict(act, key="other"))["actual"], False)   # a different trade
        self.assertEqual(carriercalc.observe_actual(self.P, {"ts": "t3", "system": "Elsewhere"}, act), act)

    def test_instructions(self):
        r = carriercalc.calculate(self.P)
        fr = {"ts": "t", "system": "Sol", "sales": [{"name": "gold", "stock": 5, "price": 99}],
              "purchases": [{"name": "lowtemperaturediamonds", "total": 1000, "outstanding": 0, "price": 100}]}
        ins = carriercalc.instructions(r, {"system": "Sol"}, fr)
        self.assertEqual((ins["now"], [x["state"] for x in ins["steps"]]), (1, ["done", "now", "next", "next", "next"]))
        lines = ins["steps"][1]["lines"]
        self.assertEqual([x["status"] for x in lines], ["differs", "done"])      # gold sell price is off, the purchase order is right
        self.assertIn("Gold at", lines[0]["text"])
        self.assertEqual(ins["steps"][3]["lines"][0]["status"], None)              # nothing known about station 2 yet
        self.assertEqual(carriercalc.instructions(r, {"system": "Sol", "jump_to": "Alpha Centauri"}, fr)["now"], 2)
        self.assertEqual(carriercalc.instructions(r, {"system": "Alpha Centauri"}, None)["now"], 3)
        self.assertEqual(carriercalc.instructions(r, {"system": "Alpha Centauri", "jump_to": "Sol"}, None)["now"], 4)
        self.assertEqual(carriercalc.instructions(r, {"system": "Far Away"}, None)["now"], 0)


class TestFollowAndDiscord(Base):
    def setUp(self):
        super().setUp()
        self.fake = FakeDiscord()
        self.addCleanup(self.fake.close)
        self.w = JournalWriter(self.jdir, datetime(2026, 11, 29, 21, 0, tzinfo=timezone.utc), "Keaft", "F9")
        self.w.ev("CarrierStats", CarrierID=77, Callsign="ABC-123", Name="HYPERION", DockingAccess="all", FuelLevel=300,
                  SpaceUsage={"TotalCapacity": 25000, "Crew": 6050, "ShipPacks": 0, "ModulePacks": 0, "FreeSpace": 1000,
                              "Cargo": 100, "CargoSpaceReserved": 1700},
                  Finance={"CarrierBalance": 1000}, Crew=[])
        self.w.ev("CarrierLocation", CarrierID=77, StarSystem="Sol")
        self.w.ev("CarrierTradeOrder", CarrierID=77, BlackMarket=False, Commodity="tritium", PurchaseOrder=1700, Price=47000)
        self.w.close()
        self.ing.scan()
        self.ing.progress.current_cmdr = "Keaft"
        self.saved = {"system1": "Sol", "system2": "Alpha Centauri", "state": "Start > 1", "station1": "A", "station2": "B",
                      "c1": {"name": "Gold", "buy": 100, "sell": 200}, "c2": {"name": "Silver", "buy": 10, "sell": 20}}
        self._save(self.saved)
        self.cfg = {"url": self.fake.url, "auto": True}
        self.up = autopost.Updater(self.database, threading.RLock(), self.ing.progress,
                                   lambda: self.cfg, lambda c: self.cfg.update(c), interval=0.05)
        self.up.strict = False

    def _save(self, p):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('carrier_calc', ?)", (json.dumps(p),))

    def test_space_from_the_journal(self):
        info = queries.carrier_info(self.conn, "Keaft")
        sp = carriercalc.space(info["carrier"], info["frontier"])
        self.assertEqual((sp["services"], sp["tritium"], sp["amount"]), (6050, 1700, 17250))

    def test_posts_once_then_edits_the_same_message(self):
        self.assertTrue(self.up.tick()["ok"])
        self.assertEqual([c[0] for c in self.fake.calls], ["POST"])
        self.assertIn("wait=true", self.fake.calls[0][1])
        self.assertTrue(self.fake.calls[0][3].startswith("ED-Slipstream"))              # Discord rejects the default urllib agent
        self.assertEqual(self.fake.calls[0][2]["allowed_mentions"], {"parse": []})
        self.assertEqual(self.cfg["message_id"], "1")
        self.up.tick()                                                              # nothing changed: nothing sent
        self.assertEqual(len(self.fake.calls), 1)
        self._save(dict(self.saved, c1={"name": "Gold", "buy": 100, "sell": 300}))   # the prices changed
        self.up.tick()
        self.assertEqual([c[0] for c in self.fake.calls], ["POST", "PATCH"])
        self.assertTrue(self.fake.calls[1][1].endswith("/messages/1"))
        self.assertEqual(len(self.fake.messages), 1)                                # still one message

    def test_follows_the_carrier_and_updates(self):
        self.up.tick()
        w = JournalWriter(self.jdir, datetime(2026, 11, 29, 22, 0, tzinfo=timezone.utc), "Keaft", "F9")
        w.ev("CarrierJumpRequest", CarrierID=77, SystemName="Alpha Centauri", DepartureTime="2026-11-29T22:10:00Z")
        w.close()
        self.ing.scan()
        self.ing.progress.current_cmdr = "Keaft"        # (the shared fixture's own commander would win the scan)
        self.up.tick()
        p = queries.carrier_calc_saved(self.conn)
        self.assertEqual(p["state"], "Transit 1 > 2")
        self.assertEqual(p["arrival"], 1795990200)                                  # 22:10 UTC
        self.assertIn("IN TRANSIT", self.fake.messages["1"])
        w = JournalWriter(self.jdir, datetime(2026, 11, 29, 22, 15, tzinfo=timezone.utc), "Keaft", "F9")
        w.ev("CarrierJump", MarketID=77, StationName="ABC-123", StarSystem="Alpha Centauri")
        w.close()
        self.ing.scan()
        self.ing.progress.current_cmdr = "Keaft"        # (the shared fixture's own commander would win the scan)
        self.up.tick()
        self.assertEqual(queries.carrier_calc_saved(self.conn)["state"], "Trade 1")
        self.assertIn("UNLOADING", self.fake.messages["1"])
        self.assertEqual(len(self.fake.messages), 1)

    def test_frontier_reading_shows_loaded_and_pending(self):
        from edslipstream import capi
        self._save(dict(self.saved, state="Initial Load > 1", cargo_auto=False, cargo=1000,
                        c1={"name": "Gold", "buy": 100, "sell": 200}))
        reading = {"name": {"callsign": "ABC-123", "vanityName": ""}, "currentStarSystem": "Sol", "balance": "1",
                   "capacity": {"crew": 6050, "freeSpace": 100},
                   "orders": {"commodities": {"sales": [{"name": "gold", "stock": 990, "price": 110}], "purchases": []}}}
        self.assertTrue(capi.ingest(self.database, threading.RLock(), "Keaft", reading))
        self.up.tick()
        self.assertEqual(queries.carrier_calc_saved(self.conn)["state"], "Pending 1")
        act = queries.carrier_actual_saved(self.conn)
        self.assertEqual(act["c1"], {})                                            # sale order seen for gold (c1) is not for this side
        self.assertEqual(carriercalc.calculate(queries.carrier_calc_saved(self.conn), None, act)["params"]["system1"], "Sol")

    def test_cancelled_jump_and_follow_off(self):
        w = JournalWriter(self.jdir, datetime(2026, 11, 29, 22, 0, tzinfo=timezone.utc), "Keaft", "F9")
        w.ev("CarrierJumpRequest", CarrierID=77, SystemName="Alpha Centauri", DepartureTime="2026-11-29T22:10:00Z")
        w.ev("CarrierJumpCancelled", CarrierID=77)
        w.close()
        self.ing.scan()
        self.assertIsNone(queries.carrier_info(self.conn, "Keaft")["carrier"]["jump_to"])
        self._save(dict(self.saved, auto_state=False))
        self.up.tick()
        self.assertEqual(queries.carrier_calc_saved(self.conn)["state"], "Start > 1")     # left alone

    def test_deleted_message_is_posted_again_and_new_starts_fresh(self):
        self.up.tick()
        self.fake.deleted.add("1")
        self._save(dict(self.saved, c1={"name": "Gold", "buy": 100, "sell": 400}))
        self.up.tick()
        self.assertEqual([c[0] for c in self.fake.calls], ["POST", "PATCH", "POST"])
        self.assertEqual(self.cfg["message_id"], "2")
        self.up.tick(new=True)
        self.assertEqual(self.cfg["message_id"], "3")

    def test_off_and_errors(self):
        self.cfg["auto"] = False
        self.up.tick()
        self.assertEqual(self.fake.calls, [])                                       # auto off: nothing until asked
        self.assertTrue(self.up.tick(force=True)["ok"])
        self.cfg["auto"] = True
        self._save(dict(self.saved, c1={"name": "Gold", "buy": 100, "sell": 500}))
        self.fake.limit = 1
        st = self.up.tick()
        self.assertFalse(st["ok"])
        self.assertIn("rate limited", st["text"])
        self.assertNotIn("abc", st["text"])
        before = len(self.fake.calls)
        self.up.tick()                                                              # backing off: no new request
        self.assertEqual(len(self.fake.calls), before)
        self.up._retry = 0
        self.assertTrue(self.up.tick()["ok"])
        self.cfg["url"] = "http://127.0.0.1:1/api/webhooks/1/x"
        self.assertFalse(self.up.tick(force=True)["ok"])                            # unreachable: reported, not raised

    def test_url_checks(self):
        ok = "https://discord.com/api/webhooks/123456/abcDEF-_ghi"
        self.assertTrue(autopost.valid_url(ok))
        self.assertTrue(autopost.valid_url("https://discordapp.com/api/v10/webhooks/1/x"))
        for bad in ("", "http://discord.com/api/webhooks/1/x", "https://evil.example/api/webhooks/1/x",
                    "https://discord.com.evil.example/api/webhooks/1/x", "https://discord.com/api/webhooks/x/y"):
            self.assertFalse(autopost.valid_url(bad), bad)
        self.assertEqual(autopost.mask(ok), "…/webhooks/123456/abcD…")
        self.assertNotIn("ghi", autopost.mask(ok))


if __name__ == "__main__":
    unittest.main()
