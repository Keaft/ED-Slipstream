"""Missions, with a massacre-stack tracker.

Why massacres are hard: the journal never says "this kill counted for mission X".
A Bounty event only says which faction the victim belonged to.

The rule we model (the same one EDMMC uses, and how stacking works in game):
  * Each kill of a pirate from the target faction advances ONE mission from EACH
    mission-giving faction that has a massacre against that target.
  * Within one giver, missions fill oldest-first; extra kills spill into the next one.
  * One bounty may be worth more than one kill. In your 2025 stack it was worth 2. We learn this
    from the first "objective complete" of a stack (see _learn_weight) and rescale.

What we do better than a live-only tracker:
  * We have your whole journal history in the database, so state survives restarts and
    is rebuilt exactly, with no guessing on launch.
  * MissionRedirected ("objective complete") is ground truth. We snap to it and record
    how far off we were (redirect_drift) so you can see how trustworthy the estimate is.
  * You can calibrate any mission from the UI. The calibration is stored separately and
    survives a database rebuild.
  * Non-pirate massacre missions are flagged and kept out of the queue so they can't
    swallow kills.
"""
from __future__ import annotations

from ..journal import Context, on

ACTIVE = ("active", "redirected")


def _mid(v):
    """Mission IDs are unsigned 64-bit in the journal, but SQLite integers are signed. A few IDs
    in real journals are above 2**63, so wrap those the same way every time (still unique)."""
    if isinstance(v, int) and v >= 1 << 63:
        return v - (1 << 64)
    return v


def is_pirate_target(target_type: str | None) -> bool:
    return not target_type or "pirate" in target_type.lower()


@on("MissionAccepted")
def accepted(ctx: Context, e: dict) -> None:
    mid = _mid(e.get("MissionID"))
    if mid is None:
        return
    name = e.get("Name", "")
    is_massacre = 1 if "massacre" in name.lower() else 0
    adj = ctx.conn.execute("SELECT adjust FROM mission_adjust WHERE mission_id=?", (mid,)).fetchone()
    here = ctx.conn.execute("SELECT docked, station FROM commanders WHERE name=?", (ctx.cmdr,)).fetchone()
    station = here["station"] if here and here["docked"] else None
    ctx.conn.execute("""
        INSERT OR REPLACE INTO missions(mission_id, cmdr, name, title, faction, target_faction, target_type,
            kill_count, reward, wing, accepted_ts, expiry, dest_system, dest_station, status,
            is_massacre, kills, adjust, accepted_station)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'active', ?, 0, ?, ?)""",
        (mid, ctx.cmdr, name, e.get("LocalisedName") or name, e.get("Faction"),
         e.get("TargetFaction_Localised") or e.get("TargetFaction"),
         e.get("TargetType_Localised") or e.get("TargetType"),
         e.get("KillCount"), e.get("Reward"), 1 if e.get("Wing") else 0, e["timestamp"],
         e.get("Expiry"), e.get("DestinationSystem"), e.get("DestinationStation"),
         is_massacre, adj["adjust"] if adj else 0, station))
    if e.get("Commodity") and e.get("Count"):               # a cargo mission: remember what and how much
        ctx.conn.execute("UPDATE missions SET commodity=?, cargo_count=? WHERE mission_id=?",
                         (e.get("Commodity_Localised") or (e.get("Commodity") or "").lstrip("$").rstrip(";").title(), int(e["Count"]), mid))


@on("CargoDepot")
def cargo_depot(ctx: Context, e: dict) -> None:
    """Hauling missions that take several trips: the game keeps count of what has been picked up and handed in."""
    mid = _mid(e.get("MissionID"))
    if mid is None:
        return
    total = e.get("TotalItemsToDeliver")
    ctx.conn.execute("""UPDATE missions SET cargo_depot=1, cargo_collected=COALESCE(?, cargo_collected),
                        cargo_delivered=COALESCE(?, cargo_delivered), cargo_count=COALESCE(?, cargo_count),
                        commodity=COALESCE(commodity, ?) WHERE mission_id=?""",
                     (e.get("ItemsCollected"), e.get("ItemsDelivered"), total or None,
                      e.get("CargoType_Localised") or (e.get("CargoType") or "").title() or None, mid))


@on("MissionRedirected")
def redirected(ctx: Context, e: dict) -> None:
    mid = _mid(e.get("MissionID"))
    row = ctx.conn.execute("SELECT * FROM missions WHERE mission_id=?", (mid,)).fetchone()
    if not row:
        return
    drift = None
    if row["is_massacre"] and row["kill_count"]:
        _learn_weight(ctx, row)
        row = ctx.conn.execute("SELECT * FROM missions WHERE mission_id=?", (mid,)).fetchone()
        drift = row["kill_count"] - (row["kills"] + row["adjust"])
        if abs(drift) < get_weight(ctx.conn, ctx.cmdr):
            drift = 0        # an odd mission size can't be hit exactly when kills count double
    ctx.conn.execute("""UPDATE missions SET status='redirected', dest_system=COALESCE(?, dest_system),
                        dest_station=COALESCE(?, dest_station), redirect_drift=? WHERE mission_id=?""",
                     (e.get("NewDestinationSystem"), e.get("NewDestinationStation"), drift, mid))


def get_weight(conn, cmdr: str) -> int:
    r = conn.execute("SELECT value FROM meta WHERE key=?", (f"kill_weight:{cmdr}",)).fetchone()
    return int(r["value"]) if r else 1


def _learn_weight(ctx: Context, row) -> None:
    """Work out how many mission kills one Bounty is worth.

    Your 2025 journals show a stack where every pirate kill advanced the missions by ~2
    (a 15-kill mission finished after 8 bounties; 126 kills of need after 64 bounties), while
    2019 journals show 1. So rather than hard-coding it, we compare the mission's own credited
    kills with what the game said it needed at the moment of "objective complete".
    """
    w = get_weight(ctx.conn, ctx.cmdr)
    credited = row["kills"]                      # already multiplied by the weight in force
    if credited < 4 or row["adjust"]:
        return
    implied = w * row["kill_count"] / credited   # need per raw bounty
    new = 2 if 1.7 <= implied <= 2.4 else 1 if 0.85 <= implied <= 1.3 else w
    if new == w:
        return
    ctx.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)", (f"kill_weight:{ctx.cmdr}", str(new)))
    # Re-scale what is already counted on the other open missions.
    ctx.conn.execute("UPDATE missions SET kills = kills * ? / ? WHERE cmdr=? AND status='active' AND is_massacre=1",
                     (new, w, ctx.cmdr))


def _end(status: str):
    def handler(ctx: Context, e: dict) -> None:
        ctx.conn.execute("UPDATE missions SET status=?, ended_ts=? WHERE mission_id=?",
                         (status, e["timestamp"], _mid(e.get("MissionID"))))
    handler.__name__ = f"mission_{status}"
    return handler


on("MissionCompleted")(_end("completed"))
on("MissionFailed")(_end("failed"))
on("MissionAbandoned")(_end("abandoned"))


@on("Missions")
def missions_list(ctx: Context, e: dict) -> None:
    """At login the game lists what's still on your board. Reconcile with it."""
    active = {_mid(m["MissionID"]): m for m in e.get("Active", [])}
    complete = {_mid(m["MissionID"]) for m in e.get("Complete", [])}
    failed = {_mid(m["MissionID"]) for m in e.get("Failed", [])}
    rows = ctx.conn.execute("SELECT mission_id, status FROM missions WHERE cmdr=? AND status IN (?,?)",
                            (ctx.cmdr, *ACTIVE)).fetchall()
    for r in rows:
        mid = r["mission_id"]
        if mid in failed:
            ctx.conn.execute("UPDATE missions SET status='failed', ended_ts=? WHERE mission_id=?",
                             (e["timestamp"], mid))
        elif mid in complete and r["status"] == "active":
            ctx.conn.execute("UPDATE missions SET status='redirected' WHERE mission_id=?", (mid,))
        elif mid not in active and mid not in complete:
            # Finished/expired while we weren't looking (e.g. journals from another PC).
            ctx.conn.execute("UPDATE missions SET status='gone', ended_ts=? WHERE mission_id=?",
                             (e["timestamp"], mid))
    known = {r["mission_id"] for r in rows}
    for mid, m in active.items():
        if mid not in known:
            exists = ctx.conn.execute("SELECT 1 FROM missions WHERE mission_id=?", (mid,)).fetchone()
            if not exists:   # accepted in a journal we don't have
                name = m.get("Name", "")
                ctx.conn.execute(
                    "INSERT INTO missions(mission_id, cmdr, name, title, status, is_massacre, accepted_ts) "
                    "VALUES(?,?,?,?, 'active', ?, ?)",
                    (mid, ctx.cmdr, name, name, 1 if "massacre" in name.lower() else 0, e["timestamp"]))


@on("Bounty")
def bounty_kill(ctx: Context, e: dict) -> None:
    victim = e.get("VictimFaction_Localised") or e.get("VictimFaction")
    sysrow = ctx.conn.execute("SELECT system FROM commanders WHERE name=?", (ctx.cmdr,)).fetchone()
    ctx.conn.execute("INSERT INTO kills(cmdr, ts, victim_faction, target, reward, system) VALUES(?,?,?,?,?,?)",
                     (ctx.cmdr, e["timestamp"], victim, e.get("Target_Localised") or e.get("Target"),
                      e.get("TotalReward") or e.get("Reward"), sysrow["system"] if sysrow else None))
    if not victim:
        return
    credited = credit_massacre_kill(ctx.conn, ctx.cmdr, victim, {victim, e.get("VictimFaction")})
    if ctx.live and credited:
        ctx.set_state("kill_credit", credit_summary(ctx.conn, ctx.cmdr, victim, credited), e["timestamp"])


@on("FactionKillBond")
def bond_kill(ctx: Context, e: dict) -> None:
    """A combat-zone kill: it pays a bond, not a bounty, and counts towards no massacre mission."""
    sysrow = ctx.conn.execute("SELECT system FROM commanders WHERE name=?", (ctx.cmdr,)).fetchone()
    ctx.conn.execute("INSERT INTO kills(cmdr, ts, victim_faction, target, reward, system, kind) VALUES(?,?,?,?,?,?, 'bond')",
                     (ctx.cmdr, e["timestamp"], e.get("VictimFaction_Localised") or e.get("VictimFaction"), None,
                      e.get("Reward"), sysrow["system"] if sysrow else None))


def credit_massacre_kill(conn, cmdr: str, victim: str, aliases: set) -> list[int]:
    """Advance the oldest unfinished mission of each giver targeting this faction."""
    aliases = {a for a in aliases if a}
    q = ",".join("?" * len(aliases))
    rows = conn.execute(f"""
        SELECT mission_id, faction, target_type, kill_count, kills, adjust FROM missions
        WHERE cmdr=? AND status='active' AND is_massacre=1 AND target_faction IN ({q})
        ORDER BY accepted_ts, mission_id""", (cmdr, *aliases)).fetchall()
    weight = get_weight(conn, cmdr)
    credited_givers: set = set()
    credited: list[int] = []
    for r in rows:
        if not is_pirate_target(r["target_type"]):
            continue
        if r["faction"] in credited_givers:
            continue
        if r["kill_count"] and r["kills"] + r["adjust"] >= r["kill_count"]:
            continue    # full; spill to this giver's next mission
        conn.execute("UPDATE missions SET kills=kills+? WHERE mission_id=?", (weight, r["mission_id"]))
        credited_givers.add(r["faction"])
        credited.append(r["mission_id"])
    return credited


def credit_summary(conn, cmdr: str, victim: str, credited: list[int]) -> dict:
    """Which missions the last kill was counted for, and where each one stands now (for the overlay popup).
    `n` is the mission's place in its giver's queue (oldest first): the one being worked on is the first not yet full."""
    out = []
    for mid in credited:
        r = conn.execute("SELECT * FROM missions WHERE mission_id=?", (mid,)).fetchone()
        if not r:
            continue
        queue = [x["mission_id"] for x in conn.execute(
            "SELECT mission_id FROM missions WHERE cmdr=? AND faction IS ? AND target_faction IS ? AND is_massacre=1 "
            "AND status='active' ORDER BY accepted_ts, mission_id", (cmdr, r["faction"], r["target_faction"]))]
        need = r["kill_count"] or 0
        done = min(need, r["kills"] + r["adjust"]) if need else r["kills"] + r["adjust"]
        out.append({"giver": r["faction"], "n": queue.index(mid) + 1 if mid in queue else 1, "of": len(queue),
                    "done": done, "need": need, "full": bool(need and done >= need)})
    return {"target": victim, "missions": out}


def calibrate(conn, mission_id: int, progress: int) -> None:
    """User says: 'this mission is actually at N kills'."""
    row = conn.execute("SELECT kills FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
    if not row:
        raise KeyError(mission_id)
    adjust = int(progress) - row["kills"]
    with conn:
        conn.execute("UPDATE missions SET adjust=? WHERE mission_id=?", (adjust, mission_id))
        conn.execute("INSERT OR REPLACE INTO mission_adjust(mission_id, adjust) VALUES(?,?)",
                     (mission_id, adjust))
