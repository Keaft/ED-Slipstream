"""The live journal log: every event as it arrives, and the filters you save for it.

Only events seen while ED Slipstream is running (or caught up on at start-up) are logged.
The one-off history import skips this on purpose, so it stays fast.
"""
from __future__ import annotations

import json

KEEP_ROWS = 20000          # the log is trimmed to roughly this many rows

# Bulky snapshots that are better served by their own feature than by a log line.
NO_STORE = frozenset({"Statistics", "Materials", "Shipyard", "Outfitting", "Market",
                      "StoredShips", "StoredModules", "NavRoute"})

# Groups the filter panel offers. Each event belongs to exactly one group; anything
# not listed here lands in "Other".
GROUPS: list[tuple[str, str, list[str]]] = [
    ("combat", "Combat", [
        "Bounty", "FactionKillBond", "CapShipBond", "Died", "Resurrect", "UnderAttack", "ShipTargeted",
        "HullDamage", "ShieldState", "Interdicted", "Interdiction", "EscapeInterdiction", "CommitCrime",
        "PVPKill", "HeatWarning", "HeatDamage", "SelfDestruct", "FighterDestroyed", "FighterRebuilt"]),
    ("travel", "Travel", [
        "StartJump", "FSDJump", "FSDTarget", "SupercruiseEntry", "SupercruiseExit",
        "SupercruiseDestinationDrop", "Location", "NavRoute", "NavRouteClear", "JetConeBoost",
        "FuelScoop", "ReservoirReplenished"]),
    ("docking", "Docking & landing", [
        "Docked", "Undocked", "DockingRequested", "DockingGranted", "DockingDenied", "DockingCancelled",
        "DockingTimeout", "Touchdown", "Liftoff", "LaunchSRV", "DockSRV", "LaunchFighter", "DockFighter",
        "Embark", "Disembark", "ApproachBody", "LeaveBody", "ApproachSettlement"]),
    ("missions", "Missions", [
        "MissionAccepted", "MissionCompleted", "MissionRedirected", "MissionFailed", "MissionAbandoned",
        "Missions", "CargoDepot"]),
    ("money", "Money & trade", [
        "MarketBuy", "MarketSell", "RedeemVoucher", "SellExplorationData", "MultiSellExplorationData",
        "SellOrganicData", "PayBounties", "PayFines", "BuyAmmo", "RefuelAll", "RefuelPartial", "Repair",
        "RepairAll", "RestockVehicle", "BuyDrones", "SellDrones", "BuyExplorationData", "NpcCrewPaidWage", "BuyTradeData", "ModuleSellRemote", "FetchRemoteModule"]),
    ("cargo", "Cargo, mining & materials", [
        "Cargo", "CollectCargo", "EjectCargo", "MiningRefined", "ProspectedAsteroid", "LaunchDrone",
        "AsteroidCracked", "MaterialCollected", "MaterialDiscarded", "MaterialTrade", "Synthesis", "CargoTransfer", "ShipLocker", "Backpack", "RepairDrone", "SearchAndRescue"]),
    ("ships", "Ships & modules", [
        "Loadout", "ShipyardBuy", "ShipyardSell", "ShipyardSwap", "ShipyardNew", "ShipyardTransfer",
        "SellShipOnRebuy", "ModuleBuy", "ModuleSell", "ModuleStore", "ModuleRetrieve", "ModuleSwap",
        "ModuleInfo", "SetUserShipName", "VehicleSwitch", "AfmuRepairs", "EngineerCraft", "EngineerContribution", "TechnologyBroker", "RebootRepair", "SuitLoadout"]),
    ("exploration", "Exploration", [
        "Scan", "ScanBaryCentre", "FSSDiscoveryScan", "FSSSignalDiscovered", "FSSAllBodiesFound",
        "FSSBodySignals", "SAAScanComplete", "SAASignalsFound", "DiscoveryScan", "CodexEntry",
        "NavBeaconScan", "Scanned", "ScanOrganic", "Screenshot", "DataScanned", "DatalinkScan", "USSDrop"]),
    ("comms", "Chat & wings", [
        "ReceiveText", "SendText", "WingJoin", "WingAdd", "WingLeave", "WingInvite", "Friends", "SharedBookmarkToSquadron"]),
    ("crew", "Crew", [
        "CrewHire", "CrewFire", "CrewAssign", "CrewLaunchFighter", "CrewMemberJoins", "CrewMemberQuits",
        "CrewMemberRoleChange", "EndCrewSession"]),
    ("carrier", "Fleet carrier", [
        "CarrierBuy", "CarrierStats", "CarrierJump", "CarrierJumpRequest", "CarrierJumpCancelled",
        "CarrierDepositFuel", "CarrierDockingPermission", "CarrierBankTransfer", "CarrierFinance",
        "CarrierTradeOrder", "CarrierDecommission", "CarrierCancelDecommission", "CarrierCrewServices",
        "CarrierModulePack", "CarrierShipPack", "CarrierNameChanged", "CarrierLocation", "FCMaterials"]),
    ("session", "Session & status", [
        "Commander", "LoadGame", "Shutdown", "Continued", "Progress", "Rank", "Reputation", "Powerplay",
        "Promotion", "EngineerProgress", "Music", "SquadronStartup", "ClearSavedGame", "NewCommander", "PowerplayJoin", "GameModeChange", "CommunityGoal"]),
]
OTHER = ("other", "Other (anything not listed)")


def _build_map() -> dict[str, str]:
    m: dict[str, str] = {}
    for gid, _label, events in GROUPS:
        for ev in events:
            assert ev not in m, f"{ev} is listed in two groups"
            m[ev] = gid
    return m


EVENT_GROUP = _build_map()

# Chatty events hidden until you say otherwise.
DEFAULT_FILTERS = {
    "hidden_events": ["Music", "ReceiveText", "FSSSignalDiscovered", "FSSDiscoveryScan", "NavRoute",
                      "NavRouteClear", "ShipTargeted", "Scanned", "ReservoirReplenished", "ShieldState",
                      "Friends", "Cargo", "Screenshot"],
    "hide_other": False,
    "max_lines": 300,                  # how many matching lines the log keeps on screen
}
MIN_LINES, MAX_LINES = 20, 2000


def meta() -> dict:
    return {
        "groups": [{"id": gid, "label": label,
                    "events": [e for e in events if EVENT_GROUP[e] == gid]}
                   for gid, label, events in GROUPS],
        "other": {"id": OTHER[0], "label": OTHER[1]},
        "defaults": DEFAULT_FILTERS,
    }


# ------------------------------------------------------------------ filters
def clean_filters(raw) -> dict:
    """Validate what the browser sent; raises ValueError if it isn't a filter set."""
    if not isinstance(raw, dict):
        raise ValueError("filters must be an object")
    hidden = raw.get("hidden_events", [])
    if not isinstance(hidden, list) or len(hidden) > 2000:
        raise ValueError("hidden_events must be a list")
    names = []
    for h in hidden:
        if not isinstance(h, str) or not h or len(h) > 64:
            raise ValueError("bad event name")
        names.append(h)
    n = raw.get("max_lines", DEFAULT_FILTERS["max_lines"])
    if isinstance(n, bool) or not isinstance(n, int) or not MIN_LINES <= n <= MAX_LINES:
        raise ValueError(f"max_lines must be a whole number from {MIN_LINES} to {MAX_LINES}")
    return {"hidden_events": sorted(set(names)), "hide_other": bool(raw.get("hide_other", False)),
            "max_lines": n}


def load_filters(conn) -> dict | None:
    """Your saved default, or None if you haven't saved one."""
    r = conn.execute("SELECT value FROM meta WHERE key='log_filters'").fetchone()
    if not r:
        return None
    try:
        return clean_filters(json.loads(r["value"]))
    except ValueError:
        return None


def save_filters(conn, filters: dict) -> dict:
    f = clean_filters(filters)
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('log_filters', ?)", (json.dumps(f),))
    return f


def clear_filters(conn) -> None:
    with conn:
        conn.execute("DELETE FROM meta WHERE key='log_filters'")


# ------------------------------------------------------------------ rows
def recent(conn, cmdr: str, after: int | None = None, before: int | None = None, limit: int = 400) -> dict:
    """Log rows for one commander, oldest first.

    after:  only rows newer than this id (what the live view asks for)
    before: only rows older than this id (the "load older" button)
    neither: the newest `limit` rows
    """
    limit = max(1, min(int(limit), 2000))
    if after is not None:
        rows = conn.execute("SELECT id, ts, event, data FROM event_log WHERE cmdr=? AND id>? ORDER BY id LIMIT ?",
                            (cmdr, after, limit)).fetchall()
    else:
        q = "SELECT id, ts, event, data FROM event_log WHERE cmdr=?"
        args: list = [cmdr]
        if before is not None:
            q += " AND id<?"
            args.append(before)
        rows = conn.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()[::-1]
    out = []
    for r in rows:
        try:
            data = json.loads(r["data"])
        except ValueError:
            data = {"raw": r["data"]}
        out.append({"id": r["id"], "ts": r["ts"], "event": r["event"], "data": data})
    last = conn.execute("SELECT COALESCE(MAX(id), 0) FROM event_log WHERE cmdr=?", (cmdr,)).fetchone()[0]
    first = conn.execute("SELECT COALESCE(MIN(id), 0) FROM event_log WHERE cmdr=?", (cmdr,)).fetchone()[0]
    return {"rows": out, "last_id": last, "has_older": bool(out) and out[0]["id"] > first}


def trim(conn, keep: int = KEEP_ROWS) -> None:
    conn.execute("DELETE FROM event_log WHERE id <= (SELECT MAX(id) FROM event_log) - ?", (keep,))
