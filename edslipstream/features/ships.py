"""Your fleet: every ship you own, where it is parked, and its latest loadout.

The game only writes a ship's full Loadout when you are in it (or switch to it), so a
ship you haven't flown since ED Slipstream started watching has a row but no loadout yet.
StoredShips (written when you open the shipyard) lists everything else, including
ships parked in other systems, and is what keeps sold or lost ships out of the list.
"""
from __future__ import annotations

import json

from .. import shipdata
from ..journal import Context, on
from .commander import pretty_ship


def _upsert(ctx: Context, ship_id, **fields) -> None:
    """Create the ship row if needed and set only the columns given."""
    if ship_id is None or not fields:
        return
    cols = ["cmdr", "ship_id", *fields]
    sets = ", ".join(f"{c}=excluded.{c}" for c in fields)
    ctx.conn.execute(
        f"INSERT INTO ships({', '.join(cols)}) VALUES({', '.join('?' * len(cols))}) "
        f"ON CONFLICT(cmdr, ship_id) DO UPDATE SET {sets}",
        [ctx.cmdr, ship_id, *fields.values()])


def _here(ctx: Context) -> tuple[str | None, str | None]:
    r = ctx.conn.execute("SELECT system, station, docked FROM commanders WHERE name=?", (ctx.cmdr,)).fetchone()
    if not r:
        return None, None
    return r["system"], (r["station"] if r["docked"] else None)


def _park(ctx: Context, ship_id, ts: str) -> None:
    """The ship you just swapped away from stays at the station you are docked at."""
    system, station = _here(ctx)
    _upsert(ctx, ship_id, system=system, station=station, in_transit=0, sold=0, seen_ts=ts)


@on("Loadout")
def loadout(ctx: Context, e: dict) -> None:
    if not shipdata.is_real_ship(e):
        return
    value = (e.get("HullValue") or 0) + (e.get("ModulesValue") or 0)
    _upsert(ctx, e.get("ShipID"), ship_type=pretty_ship(e), ship_name=e.get("ShipName"),
            ship_ident=e.get("ShipIdent"), loadout=json.dumps(e), ts=e["timestamp"],
            value=value or None, sold=0, in_transit=0, seen_ts=e["timestamp"])


@on("StoredShips")
def stored_ships(ctx: Context, e: dict) -> None:
    if "ShipsHere" not in e and "ShipsRemote" not in e:
        return
    ts = e["timestamp"]
    seen = set()
    for s in e.get("ShipsHere") or []:
        seen.add(s.get("ShipID"))
        _upsert(ctx, s.get("ShipID"), ship_type=pretty_ship(s, "ShipType"), ship_name=s.get("Name"),
                value=s.get("Value"), system=e.get("StarSystem"), station=e.get("StationName"),
                in_transit=0, sold=0, seen_ts=ts)
    for s in e.get("ShipsRemote") or []:
        seen.add(s.get("ShipID"))
        transit = 1 if s.get("InTransit") else 0
        _upsert(ctx, s.get("ShipID"), ship_type=pretty_ship(s, "ShipType"), ship_name=s.get("Name"),
                value=s.get("Value"), system=None if transit else s.get("StarSystem"), station=None,
                in_transit=transit, sold=0, seen_ts=ts)
    # Every owned ship is either listed here or is the one you are flying. Anything else is gone.
    row = ctx.conn.execute("SELECT ship_id FROM commanders WHERE name=?", (ctx.cmdr,)).fetchone()
    active = row["ship_id"] if row else None
    if active is None:
        return
    seen.add(active)
    for r in ctx.conn.execute("SELECT ship_id FROM ships WHERE cmdr=? AND sold=0", (ctx.cmdr,)).fetchall():
        if r["ship_id"] not in seen:
            _upsert(ctx, r["ship_id"], sold=1)


@on("ShipyardNew")
def shipyard_new(ctx: Context, e: dict) -> None:
    system, station = _here(ctx)
    _upsert(ctx, e.get("NewShipID"), ship_type=pretty_ship(e, "ShipType"), system=system, station=station,
            in_transit=0, sold=0, seen_ts=e["timestamp"])


@on("ShipyardBuy", "ShipyardSwap")
def shipyard_change(ctx: Context, e: dict) -> None:
    if e.get("StoreShipID") is not None:
        _park(ctx, e["StoreShipID"], e["timestamp"])
    if e.get("SellShipID") is not None:
        _upsert(ctx, e["SellShipID"], sold=1)
    if e["event"] == "ShipyardSwap":
        _upsert(ctx, e.get("ShipID"), ship_type=pretty_ship(e, "ShipType"), sold=0, in_transit=0,
                seen_ts=e["timestamp"])


@on("ShipyardSell", "SellShipOnRebuy")
def shipyard_sell(ctx: Context, e: dict) -> None:
    sid = e.get("SellShipID", e.get("SellShipId"))
    _upsert(ctx, sid, sold=1)


@on("ShipyardTransfer")
def shipyard_transfer(ctx: Context, e: dict) -> None:
    system, station = _here(ctx)
    _upsert(ctx, e.get("ShipID"), ship_type=pretty_ship(e, "ShipType"), system=system, station=station,
            in_transit=1, sold=0, seen_ts=e["timestamp"])


@on("SetUserShipName")
def rename(ctx: Context, e: dict) -> None:
    f = {}
    if "UserShipName" in e:
        f["ship_name"] = e["UserShipName"]
    if "UserShipId" in e:
        f["ship_ident"] = e["UserShipId"]
    _upsert(ctx, e.get("ShipID"), **f)
