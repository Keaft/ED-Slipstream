"""Commander basics: sessions, location, ship, docking requests and cargo."""
from __future__ import annotations

from .. import shipdata
from ..journal import Context, on


def pretty_ship(e: dict, key: str = "Ship") -> str | None:
    loc = e.get(key + "_Localised")
    if loc:
        return loc
    raw = e.get(key)
    if not raw:
        return None
    return SHIP_NAMES.get(raw.lower(), raw.replace("_", " ").title())


# Internal ship ids -> names players know. Unknown ones fall back to a tidy title-case.
SHIP_NAMES = {
    "adder": "Adder", "anaconda": "Anaconda", "asp": "Asp Explorer", "asp_scout": "Asp Scout",
    "belugaliner": "Beluga Liner", "cobramkiii": "Cobra Mk III", "cobramkiv": "Cobra Mk IV",
    "cobramkv": "Cobra Mk V", "corsair": "Corsair", "cutter": "Imperial Cutter",
    "diamondback": "Diamondback Scout", "diamondbackxl": "Diamondback Explorer",
    "dolphin": "Dolphin", "eagle": "Eagle", "empire_courier": "Imperial Courier",
    "empire_eagle": "Imperial Eagle", "empire_trader": "Imperial Clipper",
    "explorer_nx": "Caspian Explorer", "federation_corvette": "Federal Corvette",
    "federation_dropship": "Federal Dropship", "federation_dropship_mkii": "Federal Assault Ship",
    "federation_gunship": "Federal Gunship", "ferdelance": "Fer-de-Lance", "hauler": "Hauler",
    "independant_trader": "Keelback", "krait_light": "Krait Phantom", "krait_mkii": "Krait Mk II",
    "mamba": "Mamba", "mandalay": "Mandalay", "orca": "Orca", "panthermkii": "Panther Clipper Mk II",
    "python": "Python", "python_nx": "Python Mk II", "sidewinder": "Sidewinder",
    "type6": "Type-6 Transporter", "type7": "Type-7 Transporter", "type8": "Type-8 Transporter",
    "type9": "Type-9 Heavy", "type9_military": "Type-10 Defender", "typex": "Alliance Chieftain",
    "typex_2": "Alliance Crusader", "typex_3": "Alliance Challenger", "viper": "Viper Mk III",
    "viper_mkiv": "Viper Mk IV", "vulture": "Vulture", "smallcombat01_nx": "Kestrel Mk II",
}


RESUME_GAP = 30 * 60      # seconds: back in the game within this long of the last event and it is the same sitting


def _parse(ts):
    from datetime import datetime, timezone
    try:
        return datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


@on("LoadGame")
def load_game(ctx: Context, e: dict) -> None:
    c = ctx.conn
    c.execute("""UPDATE commanders SET game_mode=?, ship_id=COALESCE(?, ship_id),
                 ship_type=COALESCE(?, ship_type), ship_name=COALESCE(?, ship_name),
                 ship_ident=COALESCE(?, ship_ident) WHERE name=?""",
              (e.get("GameMode"), e.get("ShipID"), pretty_ship(e), e.get("ShipName"),
               e.get("ShipIdent"), ctx.cmdr))
    # A LoadGame starts a play session, unless you are coming straight back from a crash or a quick restart: then the
    # earlier session carries on, its figures kept, and the time the game was down is left out of its hours.
    prev = c.execute("SELECT id, last_ts, gap_s FROM sessions WHERE cmdr=? ORDER BY start_ts DESC, id DESC LIMIT 1", (ctx.cmdr,)).fetchone()
    gap = None
    if prev:
        a, b = _parse(max(prev["last_ts"], ctx.extra.get("prev_ts") or "")), _parse(e["timestamp"])    # the session row is only brought up to date after a batch
        gap = (b - a).total_seconds() if a and b else None
    if prev and gap is not None and 0 <= gap < RESUME_GAP:
        c.execute("UPDATE sessions SET end_ts=NULL, last_ts=?, gap_s=gap_s+?, game_mode=COALESCE(?, game_mode) WHERE id=?",
                  (e["timestamp"], int(gap), e.get("GameMode"), prev["id"]))
    else:
        c.execute("UPDATE sessions SET end_ts=last_ts WHERE cmdr=? AND end_ts IS NULL", (ctx.cmdr,))
        c.execute("INSERT INTO sessions(cmdr, start_ts, last_ts, game_mode) VALUES(?,?,?,?)",
                  (ctx.cmdr, e["timestamp"], e["timestamp"], e.get("GameMode")))
    ctx.clear_state("docking")


@on("Shutdown")
def shutdown(ctx: Context, e: dict) -> None:
    ctx.conn.execute("UPDATE sessions SET end_ts=?, last_ts=? WHERE cmdr=? AND end_ts IS NULL",
                     (e["timestamp"], e["timestamp"], ctx.cmdr))
    ctx.clear_state("docking")


def _faction_name(f):
    """StationFaction is {"Name": ...} in the journal (older ones a bare string)."""
    return f.get("Name") if isinstance(f, dict) else f


@on("Location", "FSDJump", "CarrierJump")
def location(ctx: Context, e: dict) -> None:
    docked = 1 if e.get("Docked") else 0
    pos = e.get("StarPos")
    if e.get("StarSystem") and isinstance(pos, list) and len(pos) == 3:           # where systems are (for "within N light years")
        ctx.conn.execute("INSERT OR REPLACE INTO systems(name, x, y, z) VALUES(?,?,?,?)", (e["StarSystem"], *pos))
    ctx.conn.execute("UPDATE commanders SET system=?, system_address=COALESCE(?, system_address), docked=?, station=?, station_type=?, station_faction=? WHERE name=?",
                     (e.get("StarSystem"), e.get("SystemAddress"), docked,
                      e.get("StationName") if docked else None,
                      e.get("StationType") if docked else None,
                      _faction_name(e.get("StationFaction")) if docked else None, ctx.cmdr))


@on("Docked")
def docked(ctx: Context, e: dict) -> None:
    ctx.conn.execute("UPDATE commanders SET docked=1, station=?, station_type=?, station_faction=?, system=COALESCE(?, system), "
                     "system_address=COALESCE(?, system_address) WHERE name=?",
                     (e.get("StationName"), e.get("StationType"), _faction_name(e.get("StationFaction")),
                      e.get("StarSystem"), e.get("SystemAddress"), ctx.cmdr))
    ctx.clear_state("docking")
    if e.get("MarketID") and e.get("StationType"):          # remembered for the trade routes' landing-pad filter
        ctx.conn.execute("INSERT OR REPLACE INTO eddn_stations(market_id, type) VALUES(?,?)", (e["MarketID"], e["StationType"]))


@on("Undocked")
def undocked(ctx: Context, e: dict) -> None:
    ctx.conn.execute("UPDATE commanders SET docked=0 WHERE name=?", (ctx.cmdr,))


@on("Loadout")
def loadout(ctx: Context, e: dict) -> None:
    if not shipdata.is_real_ship(e):
        return
    ship_type = pretty_ship(e)
    ctx.conn.execute("""UPDATE commanders SET ship_id=?, ship_type=?, ship_name=?, ship_ident=?,
                        cargo_capacity=? WHERE name=?""",
                     (e.get("ShipID"), ship_type, e.get("ShipName"), e.get("ShipIdent"),
                      e.get("CargoCapacity"), ctx.cmdr))


# ---------------------------------------------------------------- docking / pad
DOCKING_CLEAR = ("DockingCancelled", "DockingTimeout", "DockingDenied", "StartJump")


@on("DockingGranted")
def docking_granted(ctx: Context, e: dict) -> None:
    ctx.set_state("docking", {
        "pad": e.get("LandingPad"),
        "station": e.get("StationName"),
        "station_type": e.get("StationType"),
        "market_id": e.get("MarketID"),
    }, e["timestamp"])


@on(*DOCKING_CLEAR)
def docking_clear(ctx: Context, e: dict) -> None:
    ctx.clear_state("docking")


# ---------------------------------------------------------------- cargo
@on("Cargo")
def cargo(ctx: Context, e: dict) -> None:
    # Only the "Ship" hold; the full list is in the event at login and in Cargo.json.
    if e.get("Vessel", "Ship") != "Ship" or "Inventory" not in e:
        return
    ctx.set_state("cargo", inventory_from(e), e["timestamp"])


def inventory_from(e: dict) -> list[dict]:
    items = []
    for it in e.get("Inventory", []):
        items.append({
            "name": it.get("Name_Localised") or (it.get("Name") or "").title(),
            "count": it.get("Count", 0),
            "stolen": it.get("Stolen", 0),
            "mission": bool(it.get("MissionID")),
        })
    items.sort(key=lambda x: (-x["count"], x["name"]))
    return items
