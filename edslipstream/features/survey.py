"""What your own scans say about star systems and bodies, for the colonisation planner.

Scan, FSSBodySignals / SAASignalsFound (biological and geological signal counts), FSSDiscoveryScan (how many bodies a
system has) and the population on arrival all land in the KEPT `bodies` / `psys` tables, source 'journal'.
"""
from __future__ import annotations

import json

from ..journal import Context, on

G = 9.80665


def body_from_scan(e: dict) -> dict | None:
    """The planner's view of one Scan event (journal or EDDN: the fields are the same)."""
    if e.get("BodyID") is None or not e.get("SystemAddress"):
        return None
    if e.get("StarType"):
        sub = f"{e['StarType']} star"
        return {"kind": "star", "subtype": sub, "dist_ls": e.get("DistanceFromArrivalLS")}
    if not e.get("PlanetClass"):
        return None                                   # belt clusters and rings are scanned separately and carry no PlanetClass
    atmo = (e.get("AtmosphereType") or "").strip().lower()
    rings = [r.get("RingClass", "").replace("eRingClass_", "") for r in e.get("Rings") or []]
    grav = e.get("SurfaceGravity")
    rad = e.get("Radius")
    return {"kind": "planet", "subtype": e["PlanetClass"], "dist_ls": e.get("DistanceFromArrivalLS"),
            "landable": int(bool(e.get("Landable"))), "gravity_g": round(grav / G, 3) if isinstance(grav, (int, float)) else None,
            "temp_k": e.get("SurfaceTemperature"), "radius_km": round(rad / 1000) if isinstance(rad, (int, float)) else None,
            "atmosphere": int(bool(atmo) and atmo not in ("none", "no atmosphere")),
            "terraformable": int(e.get("TerraformState") == "Terraformable"),
            "volcanism": int(bool(e.get("Volcanism"))), "reserve": e.get("ReserveLevel", "").replace("Resources", "") or None,
            "rings": json.dumps(rings)}


def store_scan(conn, e: dict, source: str) -> bool:
    b = body_from_scan(e)
    if not b:
        return False
    cols = ["address", "body_id", "source", "system", "name", "ts"] + list(b)
    vals = [e["SystemAddress"], e["BodyID"], source, e.get("StarSystem"), e.get("BodyName"), e.get("timestamp")] + list(b.values())
    # keep the signal counts a later FSS/SAA message gave us when the scan is seen again
    old = conn.execute("SELECT bio, geo FROM bodies WHERE address=? AND body_id=? AND source=?",
                       (e["SystemAddress"], e["BodyID"], source)).fetchone()
    if old:
        cols += ["bio", "geo"]
        vals += [old["bio"], old["geo"]]
    conn.execute(f"INSERT OR REPLACE INTO bodies({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)
    return True


def store_signals(conn, e: dict, source: str) -> bool:
    addr, bid = e.get("SystemAddress"), e.get("BodyID")
    if not addr or bid is None:
        return False
    bio = geo = 0
    for s in e.get("Signals") or []:
        t = s.get("Type") or ""
        if "Biological" in t:
            bio = s.get("Count") or 0
        elif "Geological" in t:
            geo = s.get("Count") or 0
    conn.execute("INSERT OR IGNORE INTO bodies(address, body_id, source, system, name, ts) VALUES(?,?,?,?,?,?)",
                 (addr, bid, source, e.get("StarSystem"), e.get("BodyName"), e.get("timestamp")))
    conn.execute("UPDATE bodies SET bio=?, geo=? WHERE address=? AND body_id=? AND source=?", (bio, geo, addr, bid, source))
    return True


def store_system(conn, e: dict) -> bool:
    addr = e.get("SystemAddress")
    if not addr:
        return False
    name = e.get("StarSystem") or e.get("SystemName")
    old = conn.execute("SELECT * FROM psys WHERE address=?", (addr,)).fetchone()
    pop = e.get("Population", old["population"] if old else None)
    econ = e.get("SystemEconomy_Localised") or (old["economy"] if old else None)
    alle = e.get("SystemAllegiance") if "SystemAllegiance" in e else (old["allegiance"] if old else None)
    count = e.get("BodyCount") if e.get("BodyCount") is not None else (old["body_count"] if old else None)
    conn.execute("INSERT OR REPLACE INTO psys(address, name, population, economy, allegiance, body_count, ts) VALUES(?,?,?,?,?,?,?)",
                 (addr, name or (old["name"] if old else None), pop, econ, alle, count, e.get("timestamp")))
    return True


@on("Scan")
def scan(ctx: Context, e: dict) -> None:
    store_scan(ctx.conn, e, "journal")


@on("FSSBodySignals", "SAASignalsFound")
def signals(ctx: Context, e: dict) -> None:
    store_signals(ctx.conn, e, "journal")


@on("FSSDiscoveryScan")
def discovery(ctx: Context, e: dict) -> None:
    store_system(ctx.conn, dict(e, BodyCount=e.get("BodyCount")))


@on("FSDJump", "Location", "CarrierJump")
def arrival(ctx: Context, e: dict) -> None:
    store_system(ctx.conn, e)
