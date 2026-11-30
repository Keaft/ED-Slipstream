import json
import socket
import struct
import threading
import unittest
import zlib
from datetime import datetime, timedelta, timezone

from edslipstream import db, eddn


def pub_server(messages):
    """A tiny ZeroMQ PUB socket (ZMTP 3.0): does the handshake, checks the subscription, sends the messages."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    seen = {}

    def run():
        c, _ = srv.accept()
        rd = lambda n: _read(c, n)
        greeting = b"\xff" + b"\x00" * 8 + b"\x7f" + bytes([3, 0]) + b"NULL".ljust(20, b"\x00") + b"\x01" + b"\x00" * 31
        seen["greeting"] = rd(64)
        c.sendall(greeting)
        flags, size = rd(2)
        seen["ready"] = rd(size)
        ready = b"\x05READY" + b"\x0bSocket-Type" + struct.pack(">I", 3) + b"PUB"
        c.sendall(bytes([4, len(ready)]) + ready)
        flags, size = rd(2)
        seen["sub"] = (flags, rd(size))
        c.sendall(bytes([4, 5]) + b"\x04PING")                       # a command in between: must be skipped
        for m in messages:
            if len(m) < 256:
                c.sendall(bytes([0, len(m)]) + m)
            else:
                c.sendall(bytes([2]) + struct.pack(">Q", len(m)) + m)
        c.close()
        srv.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return srv.getsockname()[1], seen, t


def _read(c, n):
    b = b""
    while len(b) < n:
        b += c.recv(n - len(b))
    return b


def market(mid=1, station="Alpha Port", system="Sol", t=None, items=None):
    t = t or datetime.now(timezone.utc)
    return {"$schemaRef": "https://eddn.edcd.io/schemas/commodity/3", "header": {},
            "message": {"marketId": mid, "stationName": station, "systemName": system, "timestamp": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "commodities": items or []}}


def raw(msg):
    return zlib.compress(json.dumps(msg).encode())


def item(name, buy=0, stock=0, sell=0, demand=0):
    return {"name": name, "buyPrice": buy, "stock": stock, "sellPrice": sell, "demand": demand, "meanPrice": 1, "stockBracket": 1, "demandBracket": 1}


class TestEddn(unittest.TestCase):
    def setUp(self):
        import tempfile, pathlib
        self.dir = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.dir.name) / "t.sqlite"
        db.init(self.path)
        self.conn = db.connect(self.path)

    def tearDown(self):
        self.conn.close()
        self.dir.cleanup()

    def test_zmtp_handshake_subscription_and_messages(self):
        big = b"x" * 5000
        port, seen, t = pub_server([b"hello", big])
        sub = eddn.ZmtpSub("127.0.0.1", port, timeout=5)
        self.assertEqual(sub.recv(), b"hello")
        self.assertEqual(sub.recv(), big)                       # a long frame
        t.join(2)
        self.assertEqual(seen["greeting"][0], 0xFF)
        self.assertIn(b"Socket-Type", seen["ready"])
        self.assertTrue(seen["ready"].endswith(b"SUB"))
        self.assertEqual(seen["sub"], (0, b"\x01"))             # subscribe to everything
        with self.assertRaises(eddn.ZmtpError):
            sub.recv()                                          # the publisher hung up

    def test_names(self):
        self.assertEqual(eddn.display_name("hydrogenfuel"), "Hydrogen Fuel")
        self.assertEqual(eddn.display_name("lowtemperaturediamond"), "Low Temperature Diamonds")
        self.assertEqual(eddn.display_name("agriculturalmedicines"), "Agri-Medicines")
        self.assertEqual(eddn.display_name("hesuits"), "H.E. Suits")
        self.assertEqual(eddn.display_name("cmmcomposite"), "CMM Composite")

    def test_stores_only_real_stock_and_demand_and_skips_carriers_and_tests(self):
        m = market(items=[item("tritium", buy=40000, stock=5000), item("gold", sell=9000, demand=300), item("silver", buy=100, stock=5),
                          item("water", sell=100, demand=1)])
        self.assertEqual(eddn.handle(self.conn, raw(m)), "market")
        rows = {r["commodity"]: tuple(r)[1:] for r in self.conn.execute("SELECT commodity, buy, sell, stock, demand FROM eddn_prices")}
        self.assertEqual(rows, {"Tritium": (40000, None, 5000, 0), "Gold": (None, 9000, 0, 300)})
        self.assertIsNone(eddn.handle(self.conn, raw(market(mid=2, station="K3Y-5GL", items=[item("gold", sell=1, demand=999)]))))      # a carrier
        t = market(mid=3); t["$schemaRef"] += "/test"
        self.assertIsNone(eddn.handle(self.conn, raw(t)))
        old = market(mid=4, t=datetime.now(timezone.utc) - timedelta(days=5), items=[item("gold", sell=1, demand=999)])
        self.assertIsNone(eddn.handle(self.conn, raw(old)))
        self.assertIsNone(eddn.handle(self.conn, b"not zlib"))
        # a station seen again replaces its rows; an older message does not
        newer = market(items=[item("tritium", buy=41000, stock=6000)], t=datetime.now(timezone.utc) + timedelta(minutes=1))
        eddn.handle(self.conn, raw(newer))
        self.assertEqual([tuple(r) for r in self.conn.execute("SELECT commodity, buy FROM eddn_prices")], [("Tritium", 41000)])
        eddn.handle(self.conn, raw(market(items=[item("gold", sell=1, demand=999)], t=datetime.now(timezone.utc) - timedelta(hours=1))))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM eddn_prices").fetchone()[0], 1)

    def test_only_commonly_traded_goods_are_kept(self):
        m = market(items=[item("tobacco", buy=5000, stock=9000), item("gold", buy=9000, stock=9000), item("lowtemperaturediamond", sell=9, demand=999)])
        eddn.handle(self.conn, raw(m))
        self.assertEqual(sorted(r[0] for r in self.conn.execute("SELECT commodity FROM eddn_prices")), ["Gold", "Low Temperature Diamonds"])

    def test_systems_from_journal_messages(self):
        msg = {"$schemaRef": "https://eddn.edcd.io/schemas/journal/1", "header": {}, "message": {"event": "FSDJump", "StarSystem": "Sol", "StarPos": [0, 0, 0]}}
        self.assertEqual(eddn.handle(self.conn, raw(msg)), "system")
        self.assertEqual(eddn.coords(self.conn, "Sol"), (0, 0, 0))

    def fill(self):
        for mid, st, sy, pos, items in (
                (1, "Cheap Port", "A", [0, 0, 0], [item("tritium", buy=40000, stock=9000), item("gold", sell=60000, demand=5000)]),
                (2, "Rich Port", "B", [30, 0, 0], [item("tritium", sell=52000, demand=9000), item("gold", buy=45000, stock=5000)]),
                (3, "Far Port", "C", [900, 0, 0], [item("tritium", sell=99000, demand=9000)])):
            eddn.handle(self.conn, raw(market(mid, st, sy, items=items)))
            eddn.store_system(self.conn, sy, pos)
        self.conn.commit()

    def test_ranking_options_and_pair(self):
        self.fill()
        r = eddn.ranking(self.conn)
        self.assertEqual(r[0]["commodity"], "Tritium")                       # 99,000 at Far Port minus 40,000
        self.assertEqual((r[0]["buy_station"], r[0]["sell_station"], r[0]["profit"]), ("Cheap Port", "Far Port", 59000))
        near = eddn.ranking(self.conn, near={"pos": (0, 0, 0), "radius": 100})
        self.assertEqual([(x["commodity"], x["sell_station"], x["profit"]) for x in near],
                         [("Gold", "Cheap Port", 15000), ("Tritium", "Rich Port", 12000)])      # Far Port is out of range
        o = eddn.options(self.conn, "Tritium", near={"pos": (0, 0, 0), "radius": 100})
        self.assertEqual((o["buy"][0]["station"], o["sell"][0]["station"]), ("Cheap Port", "Rich Port"))
        self.assertEqual(eddn.ranking(self.conn, min_qty=10_000), [])         # nobody has that much
        back = eddn.pair(self.conn, ("Rich Port", "B"), ("Cheap Port", "A"))   # carry gold from Rich Port to Cheap Port
        self.assertEqual([(b["commodity"], b["profit"]) for b in back], [("Gold", 15000)])

    def test_listener_stores_what_arrives(self):
        msgs = [raw(market(items=[item("tritium", buy=40000, stock=9000)]))]
        port, seen, t = pub_server(msgs)
        ln = eddn.Listener(self.path, host="127.0.0.1", port=port)
        ln.start()
        for _ in range(100):
            if ln.stats["markets"]:
                break
            threading.Event().wait(0.05)
        ln.stop()
        self.assertEqual(ln.stats["markets"], 1)
        c = db.connect(self.path)
        for _ in range(60):                                       # committed within a couple of seconds, or when the connection ends
            if eddn.summary(c, ln)["stations"]:
                break
            threading.Event().wait(0.1)
        self.assertEqual(eddn.summary(c, ln)["stations"], 1)
        c.close()


if __name__ == "__main__":
    unittest.main()
