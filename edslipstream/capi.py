"""Fleet carrier data from Frontier's Companion API (CAPI).

ED Slipstream runs as a plugin inside EDMarketConnector (EDMC). EDMC handles the Frontier sign-in and fetches
`/fleetcarrier` itself, then hands the answer to the plugin's `capi_fleetcarrier` hook, which calls
`ingest()` below. Nothing here talks to Frontier directly.
"""
from __future__ import annotations

import calendar
import json
import time


def _hex_name(v) -> str | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        return bytes.fromhex(v).decode("utf-8")
    except ValueError:
        return v


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def summarize(d: dict) -> dict:
    """The parts of Frontier's /fleetcarrier answer we show and keep. Unknown or missing fields are skipped."""
    name = d.get("name") or {}
    fin = d.get("finance") or {}
    mf = d.get("marketFinances") or {}
    cap = d.get("capacity") or {}
    orders = (d.get("orders") or {}).get("commodities") or {}
    sales = [{"name": o.get("name"), "stock": _int(o.get("stock")), "price": _int(o.get("price")),
              "black": bool(o.get("blackmarket"))} for o in orders.get("sales") or [] if isinstance(o, dict)]
    buys = [{"name": o.get("name"), "total": _int(o.get("total")), "outstanding": _int(o.get("outstanding")),
             "price": _int(o.get("price"))} for o in orders.get("purchases") or [] if isinstance(o, dict)]
    itin = d.get("itinerary") or {}
    return {
        "callsign": name.get("callsign"),
        "name": _hex_name(name.get("filteredVanityName") or name.get("vanityName")),
        "system": d.get("currentStarSystem"),
        "balance": _int(d.get("balance")),
        "fuel": _int(d.get("fuel")),
        "state": d.get("state"),
        "theme": d.get("theme"),
        "docking": d.get("dockingAccess"),
        "capacity": {k: _int(cap.get(k)) for k in ("crew", "freeSpace", "cargoForSale", "cargoNotForSale",
                                                  "cargoSpaceReserved", "shipPacks", "modulePacks") if k in cap},
        "finance": {k: _int(fin.get(k)) for k in ("bankBalance", "bankReservedBalance", "maintenance", "maintenanceToDate",
                                                 "coreCost", "servicesCost", "servicesCostToDate", "jumpsCost",
                                                 "numJumps", "debtThreshold") if k in fin},
        "market": {k: _int(mf.get(k)) for k in ("cargoTotalValue", "allTimeProfit", "numCommodsForSale",
                                               "numCommodsPurchaseOrders", "balanceAllocForPurchaseOrders") if k in mf},
        "sales": sales, "purchases": buys,
        "distance_ly": itin.get("totalDistanceJumpedLY"),
    }


def store_capi(conn, cmdr: str, s: dict) -> bool:
    """Keep a Frontier carrier reading. Identical readings less than 6 hours apart are not repeated."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    blob = json.dumps(s, sort_keys=True)
    last = conn.execute("SELECT ts, summary FROM carrier_capi WHERE cmdr=? ORDER BY id DESC LIMIT 1", (cmdr,)).fetchone()
    if last and last["summary"] == blob and time.time() - calendar.timegm(time.strptime(last["ts"], "%Y-%m-%dT%H:%M:%SZ")) < 6 * 3600:
        return False
    with conn:
        conn.execute("INSERT INTO carrier_capi(cmdr, ts, callsign, balance, summary) VALUES(?,?,?,?,?)",
                     (cmdr, ts, s.get("callsign"), s.get("balance"), blob))
        conn.execute("DELETE FROM carrier_capi WHERE cmdr=? AND id NOT IN (SELECT id FROM carrier_capi WHERE cmdr=? ORDER BY id DESC LIMIT 500)",
                     (cmdr, cmdr))
    return True



def ingest(db, lock, cmdr: str | None, data) -> bool:
    """Summarise a /fleetcarrier answer and keep it. `data` is what EDMC passes (a dict-like). Returns True if stored."""
    if not cmdr or not data:
        return False
    try:
        raw = dict(data)
    except (TypeError, ValueError):
        return False
    summary = summarize(raw)
    if not summary.get("callsign") and summary.get("balance") is None:
        return False                     # not a carrier answer
    with lock:
        return store_capi(db.conn, cmdr, summary)
