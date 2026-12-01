"""Live commodity prices from EDDN, the Elite Dangerous Data Network.

EDDN is the free relay that tools such as EDMarketConnector send market data to. Anyone may listen: it is a ZeroMQ "publish"
socket (eddn.edcd.io:9500) that streams zlib-compressed JSON. Python's standard library has no ZeroMQ, so the few bytes of the
protocol we need (ZMTP 3.0: a greeting, a READY handshake, a subscription and plain frames) are spoken here by hand. This is
receive-only: nothing is ever sent to EDDN from here (EDMC does the sending).

What is kept (so the carrier calculator can suggest trades):
  * for each station that has been seen: only the commonly traded goods (commodities.COMMON) it really has for sale (buy price, stock) or really wants (sell price, demand),
    at least MIN_STORE tonnes either way; one row per station and commodity, replaced whenever the station is seen again;
  * the coordinates of systems (from journal messages), so "within N light years" works;
  * nothing older than MAX_AGE_H hours; fleet carriers are left out (freighters trade at stations).
It only learns what is published while ED Slipstream is running, so the list fills up over the first hours.

Being a good neighbour: EDDN is a stream, not a database to query. There is exactly ONE connection, and it only listens; we
never ask EDDN for anything. Everything the dashboard shows (trade routes, the carrier calculator's suggestions) is read from our
own SQLite copy, so opening tabs, refreshing or changing filters costs EDDN nothing. If the connection drops, reconnecting backs off
(5 s, doubling to 15 minutes) and only starts over once a connection has stayed up for two minutes.
"""
from __future__ import annotations

import json
import math
import logging
import re
import socket
import struct
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone

from . import commodities as com

log = logging.getLogger("edslipstream")

HOST, PORT = "eddn.edcd.io", 9500
MIN_STORE = 200          # tonnes of stock or demand a station needs for the price to be kept
MAX_AGE_H = 72           # prices older than this are dropped
CARRIER = re.compile(r"^[A-Z0-9]{3}-[A-Z0-9]{3}$")
NAME_ALIASES = {         # the game's internal name where it is not simply the display name without spaces
    "lowtemperaturediamond": "Low Temperature Diamonds", "agriculturalmedicines": "Agri-Medicines",
    "atmosphericextractors": "Atmospheric Processors", "terrainenrichmentsystems": "Land Enrichment Systems",
    "methanolmonohydrate": "Methanol Monohydrate Crystals", "voidopal": "Void Opals", "coolinghoses": "Micro-weave Cooling Hoses",
    "cmmcomposite": "CMM Composite", "hnshockmount": "HN Shock Mount", "hesuits": "H.E. Suits",
}
_COMMON = set(com.COMMON)
_KEYS = {re.sub(r"[^a-z0-9]", "", c.lower()): c for c in com.COMMODITIES if c}


def display_name(internal: str) -> str:
    key = re.sub(r"[^a-z0-9]", "", str(internal).lower())
    return NAME_ALIASES.get(key) or _KEYS.get(key) or _KEYS.get(key + "s") or str(internal).strip("$;").replace("_name", "").title()


# ---------------------------------------------------------------- the wire protocol (ZMTP 3.0, SUB socket, NULL security)
class ZmtpError(Exception):
    pass


class ZmtpSub:
    """A minimal ZeroMQ SUB socket: connect, subscribe to everything, then recv() whole messages."""

    def __init__(self, host: str = HOST, port: int = PORT, timeout: float = 60.0, sock: socket.socket | None = None):
        self.sock = sock or socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self._handshake()

    def _read(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ZmtpError("connection closed")
            buf += chunk
        return buf

    @staticmethod
    def _frame(flags: int, body: bytes) -> bytes:
        if len(body) < 256:
            return bytes([flags, len(body)]) + body
        return bytes([flags | 2]) + struct.pack(">Q", len(body)) + body

    def _frame_in(self) -> tuple[int, bytes]:
        flags = self._read(1)[0]
        size = struct.unpack(">Q", self._read(8))[0] if flags & 2 else self._read(1)[0]
        return flags, self._read(size)

    def _handshake(self) -> None:
        greeting = b"\xff" + b"\x00" * 8 + b"\x7f" + bytes([3, 0]) + b"NULL".ljust(20, b"\x00") + b"\x00" + b"\x00" * 31
        self.sock.sendall(greeting)
        peer = self._read(64)
        if peer[0] != 0xFF or not peer[9] & 1:
            raise ZmtpError("not a ZeroMQ peer")
        if peer[10] < 3:
            raise ZmtpError("peer speaks an old ZeroMQ version")
        ready = b"\x05READY" + b"\x0bSocket-Type" + struct.pack(">I", 3) + b"SUB"
        self.sock.sendall(self._frame(4, ready))
        flags, body = self._frame_in()
        if not flags & 4 or not body.startswith(b"\x05READY"):
            raise ZmtpError("handshake failed" + (f": {body[1:].decode('latin-1', 'replace')}" if flags & 4 else ""))
        self.sock.sendall(self._frame(0, b"\x01"))          # subscribe to every message

    def recv(self) -> bytes:
        parts = []
        while True:
            flags, body = self._frame_in()
            if flags & 4:                  # a command (e.g. a heartbeat): not a message
                continue
            parts.append(body)
            if not flags & 1:
                return b"".join(parts)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------- what to keep
def _ts(v) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def store_market(conn, m: dict, now: datetime | None = None) -> bool:
    """One commodity/3 message into the tables. Returns True if anything was kept."""
    now = now or datetime.now(timezone.utc)
    mid, station, system, t = m.get("marketId"), m.get("stationName"), m.get("systemName"), _ts(m.get("timestamp"))
    if not isinstance(mid, int) or not station or not system or not t or CARRIER.match(station):
        return False
    if t < now - timedelta(hours=MAX_AGE_H) or t > now + timedelta(minutes=10):
        return False
    prev = conn.execute("SELECT ts FROM eddn_markets WHERE market_id=?", (mid,)).fetchone()
    if prev and prev[0] >= _iso(t):
        return False
    rows = []
    for c in m.get("commodities") or []:
        if not isinstance(c, dict) or not c.get("name") or display_name(c["name"]) not in _COMMON:
            continue
        buy, stock, sell, demand = (int(c.get(k) or 0) for k in ("buyPrice", "stock", "sellPrice", "demand"))
        buy, stock = (buy, stock) if buy > 0 and stock >= MIN_STORE else (None, 0)
        sell, demand = (sell, demand) if sell > 0 and demand >= MIN_STORE else (None, 0)
        if buy or sell:
            rows.append((mid, display_name(c["name"]), buy, sell, stock, demand))
    conn.execute("DELETE FROM eddn_prices WHERE market_id=?", (mid,))
    conn.execute("INSERT OR REPLACE INTO eddn_markets(market_id, station, system, ts) VALUES(?,?,?,?)", (mid, station, system, _iso(t)))
    conn.executemany("INSERT OR REPLACE INTO eddn_prices(market_id, commodity, buy, sell, stock, demand) VALUES(?,?,?,?,?,?)", rows)
    return True


def store_system(conn, name, pos) -> bool:
    if not name or not isinstance(pos, list) or len(pos) != 3 or not all(isinstance(v, (int, float)) for v in pos):
        return False
    conn.execute("INSERT OR REPLACE INTO systems(name, x, y, z) VALUES(?,?,?,?)", (name, *pos))
    return True


PLAN_RADIUS = 40.0          # ly around the planner's start system whose scans are kept
_anchor = {"at": 0.0, "v": None}


def planner_anchor(conn, now: float | None = None):
    """(x, y, z) of the colonisation planner's start system, or None. Looked up at most every 30 s."""
    import time as _t
    t = _t.time() if now is None else now
    if t - _anchor["at"] > 30 or now is not None:
        row = conn.execute("SELECT value FROM meta WHERE key='plan_anchor'").fetchone()
        try:
            _anchor["v"] = tuple(json.loads(row[0])) if row and row[0] else None
        except (ValueError, TypeError):
            _anchor["v"] = None
        _anchor["at"] = t
    return _anchor["v"]


def _near_anchor(conn, pos) -> bool:
    a = planner_anchor(conn)
    if not a or not isinstance(pos, list) or len(pos) != 3 or not all(isinstance(v, (int, float)) for v in pos):
        return False
    return math.dist(a, pos) <= PLAN_RADIUS


def handle(conn, raw: bytes, now: datetime | None = None) -> str | None:
    """One raw EDDN message. Returns "market" or "system" when something was stored."""
    try:
        msg = json.loads(zlib.decompress(raw))
        schema, body = str(msg.get("$schemaRef", "")), msg["message"]
    except (zlib.error, ValueError, KeyError, TypeError):
        return None
    if schema.endswith("/test"):
        return None
    if "/commodity/3" in schema:
        return "market" if store_market(conn, body, now) else None
    if ("/journal/1" in schema and body.get("event") in ("Scan", "SAASignalsFound", "FSSDiscoveryScan")) or "/fssbodysignals/1" in schema:
        if not _near_anchor(conn, body.get("StarPos")):          # only the neighbourhood being planned; everything else is ignored
            return None
        from .features import survey
        ev = body.get("event")
        body = dict(body, timestamp=body.get("timestamp"))
        ok = survey.store_scan(conn, body, "eddn") if ev == "Scan" else survey.store_signals(conn, body, "eddn") \
            if (ev == "SAASignalsFound" or "/fssbodysignals/1" in schema) else survey.store_system(conn, body)
        return "bodies" if ok else None
    if "/journal/1" in schema and body.get("event") in ("FSDJump", "Location", "CarrierJump", "Docked"):
        mid, kind = body.get("MarketID"), body.get("StationType")
        if isinstance(mid, int) and isinstance(kind, str) and kind and body.get("event") in ("Location", "Docked"):
            conn.execute("INSERT OR REPLACE INTO eddn_stations(market_id, type) VALUES(?,?)", (mid, kind[:40]))
        if body.get("event") in ("FSDJump", "Location", "CarrierJump") and _near_anchor(conn, body.get("StarPos")):
            from .features import survey
            survey.store_system(conn, body)               # its population, so the planner knows what is already inhabited
        return "system" if store_system(conn, body.get("StarSystem"), body.get("StarPos")) else None
    return None


def prune(conn, now: datetime | None = None) -> None:
    cut = _iso((now or datetime.now(timezone.utc)) - timedelta(hours=MAX_AGE_H))
    with conn:
        conn.execute("DELETE FROM eddn_prices WHERE market_id IN (SELECT market_id FROM eddn_markets WHERE ts<?)", (cut,))
        conn.execute("DELETE FROM eddn_markets WHERE ts<?", (cut,))


class Listener:
    """Background thread: keep a connection to EDDN open and store what arrives (its own database connection)."""

    def __init__(self, db_path, enabled=lambda: True, host: str = HOST, port: int = PORT):
        self.db_path, self.enabled, self.host, self.port = db_path, enabled, host, port
        self.stop_event = threading.Event()
        self.stats = {"state": "starting", "messages": 0, "markets": 0, "last": None, "error": None}
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.run, name="edslipstream-eddn", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def run(self) -> None:
        from . import db
        conn = db.connect(self.db_path)
        delay = 5
        while not self.stop_event.is_set():
            if not self.enabled():
                self.stats["state"] = "off"
                self.stop_event.wait(5)
                continue
            sub, up_since = None, 0.0
            try:
                self.stats["state"] = "connecting"
                sub = ZmtpSub(self.host, self.port)
                self.stats.update(state="listening", error=None)
                log.info("EDDN: listening for market prices")
                up_since = last_commit = time.monotonic()
                last_prune = 0.0
                while not self.stop_event.is_set() and self.enabled():
                    raw = sub.recv()
                    self.stats["messages"] += 1
                    kind = handle(conn, raw)
                    if kind == "market":
                        self.stats["markets"] += 1
                        self.stats["last"] = time.time()
                    now = time.monotonic()
                    if now - last_commit > 2:
                        conn.commit()
                        last_commit = now
                    if now - last_prune > 600:
                        conn.commit()
                        prune(conn)
                        last_prune = now
            except (OSError, ZmtpError) as e:
                if sub and time.monotonic() - up_since > 120:
                    delay = 5                      # it was up for a while: an ordinary drop, try again soon
                self.stats.update(state="waiting to reconnect", error=str(e))
                log.info("EDDN: %s (retrying in %ss)", e, delay)
            except Exception:
                log.exception("EDDN listener failed")
                self.stats.update(state="waiting to reconnect", error="unexpected error, see the log")
            finally:
                try:
                    conn.commit()
                except Exception:
                    pass
                if sub:
                    sub.close()
            self.stop_event.wait(delay)
            delay = min(900, delay * 2)         # a connection that keeps failing is retried ever more rarely, up to 15 minutes
        conn.close()


# ---------------------------------------------------------------- asking the collected prices
def _cutoff(max_age_h: float) -> str:
    return _iso(datetime.now(timezone.utc) - timedelta(hours=max_age_h))


def coords(conn, system: str | None):
    r = conn.execute("SELECT x, y, z FROM systems WHERE name=?", (system or "",)).fetchone()
    return (r[0], r[1], r[2]) if r else None


def _near_sql(near):
    if not near:
        return "", []
    r = near["radius"]
    x, y, z = near["pos"]
    return (" AND s.x IS NOT NULL AND ((s.x-?)*(s.x-?)+(s.y-?)*(s.y-?)+(s.z-?)*(s.z-?))<=?", [x, x, y, y, z, z, r * r])


def _where(max_age_h, near, min_qty):
    n_sql, n_args = _near_sql(near)
    return n_sql, [_cutoff(max_age_h), *n_args, min_qty]


def ranking(conn, near=None, min_qty: int = 1000, max_age_h: float = 48, limit: int = 40) -> list[dict]:
    """The commodities with the widest gap between the cheapest station selling it and the dearest one buying it."""
    n_sql, args = _where(max_age_h, near, min_qty)
    base = ("FROM eddn_prices p JOIN eddn_markets m ON m.market_id=p.market_id LEFT JOIN systems s ON s.name=m.system "
            "WHERE m.ts>=?" + n_sql)
    buys = {r["commodity"]: dict(r) for r in conn.execute(
        f"SELECT p.commodity, MIN(p.buy) price, m.station, m.system, p.stock qty {base} AND p.buy IS NOT NULL AND p.stock>=? GROUP BY p.commodity", args)}
    sells = {r["commodity"]: dict(r) for r in conn.execute(
        f"SELECT p.commodity, MAX(p.sell) price, m.station, m.system, p.demand qty {base} AND p.sell IS NOT NULL AND p.demand>=? GROUP BY p.commodity", args)}
    out = [{"commodity": c, "buy": b["price"], "buy_station": b["station"], "buy_system": b["system"], "buy_stock": b["qty"],
            "sell": sells[c]["price"], "sell_station": sells[c]["station"], "sell_system": sells[c]["system"], "sell_demand": sells[c]["qty"],
            "profit": sells[c]["price"] - b["price"]} for c, b in buys.items() if c in sells and sells[c]["price"] > b["price"]]
    out.sort(key=lambda r: -r["profit"])
    return out[:limit]


def options(conn, commodity: str, near=None, min_qty: int = 1000, max_age_h: float = 48, n: int = 5) -> dict:
    """Where to buy (cheapest first) and sell (dearest first) one commodity; the first of each is the automatic pick."""
    n_sql, args = _where(max_age_h, near, min_qty)
    base = ("FROM eddn_prices p JOIN eddn_markets m ON m.market_id=p.market_id LEFT JOIN systems s ON s.name=m.system "
            "WHERE p.commodity=? AND m.ts>=?" + n_sql)
    a = [commodity, *args]
    buy = [dict(r) for r in conn.execute(f"SELECT m.station, m.system, p.buy price, p.stock qty, m.ts {base} AND p.buy IS NOT NULL AND p.stock>=? ORDER BY p.buy, p.stock DESC LIMIT ?", (*a, n))]
    sell = [dict(r) for r in conn.execute(f"SELECT m.station, m.system, p.sell price, p.demand qty, m.ts {base} AND p.sell IS NOT NULL AND p.demand>=? ORDER BY p.sell DESC, p.demand DESC LIMIT ?", (*a, n))]
    return {"commodity": commodity, "buy": buy, "sell": sell}


def pair(conn, buy_at: tuple[str, str], sell_at: tuple[str, str], min_qty: int = 1000, max_age_h: float = 48, limit: int = 20) -> list[dict]:
    """Commodities worth carrying from one station to another, best margin first (for the way back)."""
    q = """SELECT a.commodity, a.buy price_buy, a.stock, b.sell price_sell, b.demand, b.sell - a.buy profit
           FROM eddn_prices a JOIN eddn_markets ma ON ma.market_id=a.market_id
                JOIN eddn_prices b ON b.commodity=a.commodity JOIN eddn_markets mb ON mb.market_id=b.market_id
           WHERE LOWER(ma.station)=LOWER(?) AND LOWER(ma.system)=LOWER(?) AND LOWER(mb.station)=LOWER(?) AND LOWER(mb.system)=LOWER(?)
             AND ma.ts>=? AND mb.ts>=? AND a.buy IS NOT NULL AND a.stock>=? AND b.sell IS NOT NULL AND b.demand>=? AND b.sell>a.buy
           ORDER BY profit DESC LIMIT ?"""
    cut = _cutoff(max_age_h)
    return [dict(r) for r in conn.execute(q, (*buy_at, *sell_at, cut, cut, min_qty, min_qty, limit))]


# Station types with Large landing pads (outposts have Medium at most). Anything else unheard of counts as unknown.
LARGE_TYPES = {"Coriolis", "Orbis", "Ocellus", "AsteroidBase", "CraterPort"}
TYPE_NAMES = {"Coriolis": "Coriolis", "Orbis": "Orbis", "Ocellus": "Ocellus", "AsteroidBase": "Asteroid base", "CraterPort": "Planetary port",
              "Outpost": "Outpost", "CraterOutpost": "Planetary outpost", "MegaShip": "Megaship"}


def _dist(a, b) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def routes(conn, near=None, cargo: int = 0, hop_ly: float = 50.0, jump_range: float | None = None,
           max_age_h: float = 48, sort: str = "total", limit: int = 30, pad: str | None = None) -> list[dict]:
    """Solo freighting: buy at one station, sell at another, ranked.

    Buy stations are those within `near` (a {"pos", "radius"} like the other queries, or anywhere when None);
    the sell station may be up to `hop_ly` light years from the buy station. How much you can carry is
    min(your hold, the buy station's stock, the sell station's demand). Each route also gets the best thing to bring
    back the other way. `sort`: "total" (one way), "per_jump" (one way, per jump) or "round" (there and back, per jump).
    pad="L" keeps only stations known to have Large pads (a Coriolis, Orbis, Ocellus, asteroid base or planetary port);
    EDDN's price messages do not carry pad sizes, so a station whose type has not been heard yet is left out for a
    Large ship. A Medium (or smaller) ship can use any station."""
    hold = int(cargo or 0)
    cut = _cutoff(max_age_h)
    n_sql, n_args = _near_sql(near)
    cols = "p.commodity, m.market_id, m.station, m.system, m.ts, s.x, s.y, s.z, st.type"
    join = "LEFT JOIN systems s ON s.name=m.system LEFT JOIN eddn_stations st ON st.market_id=m.market_id"
    pad_sql = " AND st.type IN (%s)" % ",".join("'%s'" % t for t in sorted(LARGE_TYPES)) if pad == "L" else ""
    buys = conn.execute(f"SELECT {cols}, p.buy price, p.stock qty FROM eddn_prices p JOIN eddn_markets m ON m.market_id=p.market_id "
                        f"{join} WHERE m.ts>=? AND p.buy IS NOT NULL{pad_sql}{n_sql}", (cut, *n_args)).fetchall()
    wide = None
    if near:
        wide = {"pos": near["pos"], "radius": near["radius"] + hop_ly}
    w_sql, w_args = _near_sql(wide)
    sells: dict[str, list] = {}
    for r in conn.execute(f"SELECT {cols}, p.sell price, p.demand qty FROM eddn_prices p JOIN eddn_markets m ON m.market_id=p.market_id "
                          f"{join} WHERE m.ts>=? AND p.sell IS NOT NULL{pad_sql}{w_sql}", (cut, *w_args)):
        sells.setdefault(r["commodity"], []).append(r)
    for rows in sells.values():
        rows.sort(key=lambda r: -r["price"])
    jr = jump_range if jump_range and jump_range > 0 else None
    found = []
    for a in buys:
        pa = (a["x"], a["y"], a["z"]) if a["x"] is not None else None
        for b in sells.get(a["commodity"], ()):
            if b["price"] <= a["price"]:
                break
            if b["market_id"] == a["market_id"]:
                continue
            pb = (b["x"], b["y"], b["z"]) if b["x"] is not None else None
            if a["system"] == b["system"]:
                d = 0.0
            elif pa and pb:
                d = _dist(pa, pb)
            else:
                continue
            if d > hop_ly:
                continue
            units = min(hold or 1, a["qty"], b["qty"])
            profit = b["price"] - a["price"]
            jumps = max(1, math.ceil(d / jr)) if jr else None
            found.append({"commodity": a["commodity"], "buy": a["price"], "buy_station": a["station"], "buy_system": a["system"],
                          "buy_stock": a["qty"], "sell": b["price"], "sell_station": b["station"], "sell_system": b["system"],
                          "sell_demand": b["qty"], "profit": profit, "units": units, "total": profit * units,
                          "ly": round(d, 1), "jumps": jumps, "ts": min(a["ts"], b["ts"]), "margin": round(100 * profit / a["price"]),
                          "buy_type": TYPE_NAMES.get(a["type"], a["type"]), "sell_type": TYPE_NAMES.get(b["type"], b["type"])})
    per = lambda r: r["total"] / (r["jumps"] or max(1, math.ceil(r["ly"] / 30)))
    key = (lambda r: -r["profit"]) if sort == "per_t" else (lambda r: -per(r)) if sort == "per_jump" else (lambda r: -r["total"])
    found.sort(key=key)
    best, seen = [], set()
    for r in found:                                   # one row per pair of stations: its best commodity
        k = (r["buy_station"], r["buy_system"], r["sell_station"], r["sell_system"])
        if k not in seen:
            seen.add(k)
            best.append(r)
        if len(best) >= max(limit, 60 if sort == "round" else limit):
            break
    for r in best:
        back = pair(conn, (r["sell_station"], r["sell_system"]), (r["buy_station"], r["buy_system"]), min_qty=1, max_age_h=max_age_h, limit=10)
        opts = [dict(x, units=min(hold or 1, x["stock"], x["demand"])) for x in back]
        for x in opts:
            x["total"] = x["profit"] * x["units"]
        top = max(opts, key=lambda x: x["total"], default=None)
        r["back"] = ({"commodity": top["commodity"], "buy": top["price_buy"], "sell": top["price_sell"], "profit": top["profit"],
                      "units": top["units"], "total": top["total"], "stock": top["stock"], "demand": top["demand"],
                      "margin": round(100 * top["profit"] / top["price_buy"]) if top["price_buy"] else 0} if top else None)
        r["round_total"] = r["total"] + (top["total"] if top else 0)
    if sort == "round":
        best.sort(key=lambda r: -(r["round_total"] / (2 * (r["jumps"] or max(1, math.ceil(r["ly"] / 30))))))
    return best[:limit]


def summary(conn, listener: Listener | None) -> dict:
    n = conn.execute("SELECT COUNT(*) FROM eddn_markets").fetchone()[0]
    newest = conn.execute("SELECT MAX(ts) FROM eddn_markets").fetchone()[0]
    s = dict(listener.stats) if listener else {"state": "off"}
    s.update(stations=n, pads_known=conn.execute("SELECT COUNT(*) FROM eddn_markets m JOIN eddn_stations t ON t.market_id=m.market_id").fetchone()[0],
             systems=conn.execute("SELECT COUNT(*) FROM systems").fetchone()[0], newest=newest)
    return s
