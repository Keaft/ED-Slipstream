"""Commodity prices as of the last time you opened a station's market.

The game writes Market.json whenever you open the commodity screen. We keep the latest
snapshot per station so the carrier calculator can offer real prices instead of making you
type them. Prices go stale, so every row carries the time it was seen.
"""
from __future__ import annotations

KEEP_STATIONS = 400


def record(conn, market: dict) -> bool:
    items = market.get("Items") or []
    mid = market.get("MarketID")
    if mid is None or not items:
        return False
    ts = market.get("timestamp") or ""
    prev = conn.execute("SELECT MAX(ts) FROM market_prices WHERE market_id=?", (mid,)).fetchone()[0]
    if prev and prev == ts:
        return False
    with conn:
        conn.execute("DELETE FROM market_prices WHERE market_id=?", (mid,))
        conn.executemany(
            "INSERT OR REPLACE INTO market_prices(market_id, station, system, commodity, buy, sell, stock, demand, ts) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [(mid, market.get("StationName"), market.get("StarSystem"),
              it.get("Name_Localised") or str(it.get("Name", "")).strip("$;").replace("_name", "").title(),
              it.get("BuyPrice"), it.get("SellPrice"), it.get("Stock"), it.get("Demand"), ts)
             for it in items if it.get("Name")])
        old = conn.execute("SELECT market_id FROM market_prices GROUP BY market_id ORDER BY MAX(ts) DESC LIMIT -1 OFFSET ?",
                           (KEEP_STATIONS,)).fetchall()
        for r in old:
            conn.execute("DELETE FROM market_prices WHERE market_id=?", (r[0],))
    return True


def stations(conn) -> list[dict]:
    rows = conn.execute("""SELECT market_id, station, system, MAX(ts) ts, COUNT(*) n FROM market_prices
                           GROUP BY market_id ORDER BY MAX(ts) DESC""").fetchall()
    return [dict(r) for r in rows]


def prices(conn, market_id: int) -> dict:
    """{commodity: {buy, sell, stock, demand}} for one station."""
    return {r["commodity"]: {"buy": r["buy"], "sell": r["sell"], "stock": r["stock"], "demand": r["demand"],
                             "ts": r["ts"]}
            for r in conn.execute("SELECT * FROM market_prices WHERE market_id=?", (market_id,))}
