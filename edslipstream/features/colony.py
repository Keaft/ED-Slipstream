"""Construction depots (colonisation): what a build still needs, as the game last told us.

The game writes ColonisationConstructionDepot when you are at a construction site, and again every
few seconds while you stay. Its Required / Provided figures cover everyone's deliveries, so the latest
one is the true state of the build. ColonisationContribution records what you handed over.
"""
from __future__ import annotations

import json

from ..journal import Context, on


@on("ColonisationConstructionDepot")
def depot(ctx: Context, e: dict) -> None:
    mid = e.get("MarketID")
    if mid is None:
        return
    c = ctx.conn.execute("SELECT system, system_address, station FROM commanders WHERE name=?", (ctx.cmdr,)).fetchone()
    res = [{"name": r.get("Name_Localised") or r.get("Name"), "key": r.get("Name"), "required": r.get("RequiredAmount") or 0,
            "provided": r.get("ProvidedAmount") or 0, "payment": r.get("Payment")} for r in e.get("ResourcesRequired") or []]
    ctx.conn.execute("""INSERT INTO colony_depots(cmdr, market_id, system, system_address, station, progress, complete, failed, ts, resources)
                        VALUES(?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(cmdr, market_id) DO UPDATE SET system=COALESCE(excluded.system, system),
                          system_address=COALESCE(excluded.system_address, system_address),
                          station=COALESCE(excluded.station, station), progress=excluded.progress, complete=excluded.complete,
                          failed=excluded.failed, ts=excluded.ts, resources=excluded.resources""",
                     (ctx.cmdr, mid, c["system"] if c else None, e.get("SystemAddress") or (c["system_address"] if c else None), c["station"] if c else None,
                      e.get("ConstructionProgress") or 0, int(bool(e.get("ConstructionComplete"))),
                      int(bool(e.get("ConstructionFailed"))), e["timestamp"], json.dumps(res)))


@on("ColonisationContribution")
def contribution(ctx: Context, e: dict) -> None:
    mid = e.get("MarketID")
    for r in e.get("Contributions") or []:
        ctx.conn.execute("INSERT INTO colony_given(cmdr, market_id, ts, name, amount) VALUES(?,?,?,?,?)",
                         (ctx.cmdr, mid, e["timestamp"], r.get("Name_Localised") or r.get("Name"), r.get("Amount") or 0))
