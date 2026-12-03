"""The SQLite database: every journal line is read once and its meaning stored here.

Tables split into two groups:
  * DERIVED tables can always be rebuilt from the journals (ledger, missions, ...).
  * KEPT tables hold things only you can provide (e.g. massacre calibrations) and
    survive a rebuild.
Bump SCHEMA_VERSION whenever the derived tables or their meaning change; the next
start will then quietly rebuild from the journals.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 18   # (the connection tables are KEPT, so adding them needs no rebuild)

DERIVED_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    name    TEXT PRIMARY KEY,
    offset  INTEGER NOT NULL DEFAULT 0,
    cmdr    TEXT
);

CREATE TABLE IF NOT EXISTS commanders (
    name        TEXT PRIMARY KEY,
    fid         TEXT,
    first_seen  TEXT,
    last_seen   TEXT,
    credits     INTEGER,
    game_mode   TEXT,
    ship_id     INTEGER,
    ship_type   TEXT,
    ship_name   TEXT,
    ship_ident  TEXT,
    cargo_capacity INTEGER,
    system      TEXT,
    station     TEXT,
    station_type TEXT,
    station_faction TEXT,
    docked      INTEGER DEFAULT 0,
    system_address INTEGER
);

-- Live-ish state that doesn't deserve its own table (docking request, cargo, ...)
CREATE TABLE IF NOT EXISTS state (
    cmdr  TEXT NOT NULL,
    key   TEXT NOT NULL,
    value TEXT,
    ts    TEXT,
    PRIMARY KEY (cmdr, key)
);

-- Cash in/out of your wallet. balance = our running estimate after this entry.
CREATE TABLE IF NOT EXISTS ledger (
    id       INTEGER PRIMARY KEY,
    cmdr     TEXT NOT NULL,
    ts       TEXT NOT NULL,
    event    TEXT NOT NULL,
    category TEXT NOT NULL,
    amount   INTEGER NOT NULL,
    balance  INTEGER,
    note     TEXT
);
CREATE INDEX IF NOT EXISTS ledger_cmdr_ts ON ledger(cmdr, ts);

-- Value *earned* (used for hourly income). Bounties count when you kill,
-- not when you cash them in; trade counts profit, not the sale price.
CREATE TABLE IF NOT EXISTS earnings (
    id       INTEGER PRIMARY KEY,
    cmdr     TEXT NOT NULL,
    ts       TEXT NOT NULL,
    category TEXT NOT NULL,
    amount   INTEGER NOT NULL,
    note     TEXT
);
CREATE INDEX IF NOT EXISTS earnings_cmdr_ts ON earnings(cmdr, ts);

CREATE TABLE IF NOT EXISTS sessions (
    id       INTEGER PRIMARY KEY,
    cmdr     TEXT NOT NULL,
    start_ts TEXT NOT NULL,
    last_ts  TEXT NOT NULL,
    end_ts   TEXT,
    game_mode TEXT,
    gap_s    INTEGER NOT NULL DEFAULT 0,  -- seconds between a crash or quick restart and the game coming back, left out of the hours
    idle_s   INTEGER NOT NULL DEFAULT 0   -- seconds of long silences (beyond 20 min between events): away, not play
);
CREATE INDEX IF NOT EXISTS sessions_cmdr ON sessions(cmdr, start_ts);

CREATE TABLE IF NOT EXISTS missions (
    mission_id     INTEGER PRIMARY KEY,
    cmdr           TEXT NOT NULL,
    name           TEXT,
    title          TEXT,
    faction        TEXT,
    target_faction TEXT,
    target_type    TEXT,
    kill_count     INTEGER,
    reward         INTEGER,
    wing           INTEGER DEFAULT 0,
    accepted_ts    TEXT,
    expiry         TEXT,
    dest_system    TEXT,
    dest_station   TEXT,
    status         TEXT NOT NULL,          -- active|redirected|completed|failed|abandoned|gone
    ended_ts       TEXT,
    is_massacre    INTEGER DEFAULT 0,
    kills          INTEGER DEFAULT 0,      -- kills our tracker attributed to it
    adjust         INTEGER DEFAULT 0,      -- your manual calibration (copied from mission_adjust)
    redirect_drift INTEGER,                -- how far off the tracker was when the game said "done"
    accepted_station TEXT,                 -- where you were docked when you took it
    commodity      TEXT,                   -- cargo missions: what to bring,
    cargo_count    INTEGER,                -- how many (all of it, even when more than the hold takes),
    cargo_depot    INTEGER DEFAULT 0,      -- 1 once the game reports delivery progress (CargoDepot)
    cargo_collected INTEGER DEFAULT 0,
    cargo_delivered INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS missions_cmdr_status ON missions(cmdr, status);

CREATE TABLE IF NOT EXISTS colony_depots (
    cmdr      TEXT NOT NULL,
    market_id INTEGER NOT NULL,
    system    TEXT,
    system_address INTEGER,
    station   TEXT,
    progress  REAL,
    complete  INTEGER DEFAULT 0,
    failed    INTEGER DEFAULT 0,
    ts        TEXT,
    resources TEXT,           -- JSON: [{name, key, required, provided, payment}]
    PRIMARY KEY (cmdr, market_id)
);

CREATE TABLE IF NOT EXISTS colony_given (
    id        INTEGER PRIMARY KEY,
    cmdr      TEXT NOT NULL,
    market_id INTEGER,
    ts        TEXT NOT NULL,
    name      TEXT,
    amount    INTEGER
);

CREATE TABLE IF NOT EXISTS kills (
    id             INTEGER PRIMARY KEY,
    cmdr           TEXT NOT NULL,
    ts             TEXT NOT NULL,
    victim_faction TEXT,
    target         TEXT,
    reward         INTEGER,
    system         TEXT,
    kind           TEXT NOT NULL DEFAULT 'bounty'      -- bounty | bond (a combat-zone kill)
);
CREATE INDEX IF NOT EXISTS kills_cmdr_ts ON kills(cmdr, ts);

-- Bounty and combat-bond vouchers: pending until you hand them in (RedeemVoucher), then redeemed.
CREATE TABLE IF NOT EXISTS vouchers (
    id          INTEGER PRIMARY KEY,
    cmdr        TEXT NOT NULL,
    ts          TEXT NOT NULL,
    kind        TEXT NOT NULL,              -- bounty | bond
    faction     TEXT,                       -- who pays it (the faction you redeem it with)
    amount      INTEGER NOT NULL,
    redeemed_ts TEXT,
    lost_ts     TEXT                        -- you died with it: vouchers you have not handed in are lost
);
CREATE INDEX IF NOT EXISTS vouchers_cmdr ON vouchers(cmdr, redeemed_ts, ts);

CREATE TABLE IF NOT EXISTS ships (
    cmdr       TEXT NOT NULL,
    ship_id    INTEGER NOT NULL,
    ship_type  TEXT,
    ship_name  TEXT,
    ship_ident TEXT,
    loadout    TEXT,            -- latest full Loadout event (what Coriolis / EDSY import)
    ts         TEXT,            -- when that loadout was written
    value      INTEGER,         -- ship + modules, as the game last reported it
    system     TEXT,            -- where it is parked (the active ship is located via commanders)
    station    TEXT,
    in_transit INTEGER NOT NULL DEFAULT 0,
    sold       INTEGER NOT NULL DEFAULT 0,
    seen_ts    TEXT,
    PRIMARY KEY (cmdr, ship_id)
);

-- Fleet carrier: the latest reading of each carrier you own, its own money ledger,
-- and the trade orders it currently has open.
CREATE TABLE IF NOT EXISTS carrier (
    cmdr        TEXT NOT NULL,
    carrier_id  INTEGER NOT NULL,
    name        TEXT,
    callsign    TEXT,
    system      TEXT,
    docking     TEXT,
    notorious   INTEGER,
    fuel        INTEGER,
    jump_range  REAL,
    capacity    INTEGER,
    cargo       INTEGER,
    cargo_reserved INTEGER,
    crew_space  INTEGER,
    ship_packs  INTEGER,
    module_packs INTEGER,
    free_space  INTEGER,
    balance     INTEGER,
    reserve     INTEGER,
    available   INTEGER,
    reserve_pct INTEGER,
    taxes       TEXT,           -- JSON {service: percent}
    crew        TEXT,           -- JSON list of crew roles
    decommission INTEGER NOT NULL DEFAULT 0,
    jump_to     TEXT,           -- destination of a jump that has been requested and not yet happened
    jump_at     TEXT,           -- when it leaves (ISO)
    ts          TEXT,
    PRIMARY KEY (cmdr, carrier_id)
);
CREATE TABLE IF NOT EXISTS carrier_ledger (
    id         INTEGER PRIMARY KEY,
    cmdr       TEXT NOT NULL,
    carrier_id INTEGER NOT NULL,
    ts         TEXT NOT NULL,
    event      TEXT NOT NULL,
    category   TEXT NOT NULL,
    amount     INTEGER NOT NULL,
    balance    INTEGER,          -- the carrier's balance right after this line
    note       TEXT
);
CREATE INDEX IF NOT EXISTS carrier_ledger_ts ON carrier_ledger(cmdr, carrier_id, ts);
CREATE TABLE IF NOT EXISTS carrier_orders (
    cmdr       TEXT NOT NULL,
    carrier_id INTEGER NOT NULL,
    commodity  TEXT NOT NULL,
    kind       TEXT NOT NULL,    -- 'buy' (carrier buys from you) or 'sell'
    qty        INTEGER,
    price      INTEGER,
    black      INTEGER NOT NULL DEFAULT 0,
    ts         TEXT,
    PRIMARY KEY (cmdr, carrier_id, commodity, kind)
);
"""

KEPT_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS mission_adjust (
    mission_id INTEGER PRIMARY KEY,
    adjust     INTEGER NOT NULL
);

-- The live journal log: every event seen while the app was running (not the imported
-- history). It is a KEPT table because a rebuild can't recreate it: the importer skips
-- events that no feature handles. Trimmed to the newest few thousand rows.
CREATE TABLE IF NOT EXISTS event_log (
    id    INTEGER PRIMARY KEY,
    cmdr  TEXT NOT NULL,
    ts    TEXT NOT NULL,
    event TEXT NOT NULL,
    data  TEXT NOT NULL            -- the raw journal line
);
CREATE INDEX IF NOT EXISTS event_log_cmdr ON event_log(cmdr, id);

-- Prices seen the last time you opened a station's commodity market (from Market.json).
-- Only the live file has them, so a rebuild could not recreate this: kept.
CREATE TABLE IF NOT EXISTS market_prices (
    market_id  INTEGER NOT NULL,
    station    TEXT,
    system     TEXT,
    commodity  TEXT NOT NULL,
    buy        INTEGER,          -- what the station charges you
    sell       INTEGER,          -- what the station pays you
    stock      INTEGER,
    demand     INTEGER,
    ts         TEXT,
    PRIMARY KEY (market_id, commodity)
);
CREATE INDEX IF NOT EXISTS market_prices_station ON market_prices(station, system);

-- Prices heard on EDDN (see eddn.py): the latest kept goods per station, and where systems are. Neither can be rebuilt from the journals.
CREATE TABLE IF NOT EXISTS eddn_markets (
    market_id INTEGER PRIMARY KEY,
    station   TEXT NOT NULL,
    system    TEXT NOT NULL,
    ts        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS eddn_markets_ts ON eddn_markets(ts);
CREATE TABLE IF NOT EXISTS eddn_prices (
    market_id INTEGER NOT NULL,
    commodity TEXT NOT NULL,
    buy       INTEGER,          -- what the station charges (only when it has real stock)
    sell      INTEGER,          -- what the station pays (only when it really wants it)
    stock     INTEGER,
    demand    INTEGER,
    PRIMARY KEY (market_id, commodity)
);
CREATE INDEX IF NOT EXISTS eddn_prices_commodity ON eddn_prices(commodity);
-- What kind of station a market is (Coriolis, Outpost, ...), from EDDN Docked/Location messages and your own docking.
-- EDDN's price messages do not say which landing pads a station has, but the type does: outposts have no large pads.
CREATE TABLE IF NOT EXISTS eddn_stations (
    market_id INTEGER PRIMARY KEY,
    type      TEXT NOT NULL
);
-- What is known about star systems and their bodies, for the colonisation planner. KEPT: it is filled from your own
-- journals (source 'journal'), from EDDN scans near the planner's start system ('eddn') and from EDSM ('edsm'),
-- and the last two cannot be rebuilt from your journals.
CREATE TABLE IF NOT EXISTS bodies (
    address   INTEGER NOT NULL,          -- SystemAddress
    body_id   INTEGER NOT NULL,
    source    TEXT NOT NULL,             -- journal | eddn | edsm
    system    TEXT,
    name      TEXT,
    kind      TEXT,                      -- star | planet
    subtype   TEXT,                      -- "Earth-like world", "High metal content body", "K (Yellow-Orange) Star", ...
    dist_ls   REAL,
    landable  INTEGER,
    gravity_g REAL,
    temp_k    REAL,
    radius_km REAL,
    atmosphere INTEGER,                  -- 1 has an atmosphere
    terraformable INTEGER,
    volcanism INTEGER,
    reserve   TEXT,                      -- Pristine, Major, Common, Low, Depleted
    rings     TEXT,                      -- JSON list of ring types ("Icy", "Rocky", "Metallic", "Metal Rich")
    bio       INTEGER,
    geo       INTEGER,
    ts        TEXT,
    PRIMARY KEY (address, body_id, source)
);
CREATE INDEX IF NOT EXISTS bodies_system ON bodies(system);
CREATE TABLE IF NOT EXISTS psys (
    address    INTEGER PRIMARY KEY,
    name       TEXT,
    population INTEGER,
    economy    TEXT,
    allegiance TEXT,
    body_count INTEGER,                  -- how many bodies the system has, when the game or EDSM said
    ts         TEXT
);
CREATE INDEX IF NOT EXISTS psys_name ON psys(name);
CREATE TABLE IF NOT EXISTS edsm_cache (
    key  TEXT PRIMARY KEY,
    ts   TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS systems (
    name TEXT PRIMARY KEY,
    x REAL, y REAL, z REAL
);

-- What Frontier last told EDMarketConnector about your carrier (see capi.py). Can't be rebuilt from the journals.
CREATE TABLE IF NOT EXISTS carrier_capi (
    id       INTEGER PRIMARY KEY,
    cmdr     TEXT NOT NULL,
    ts       TEXT NOT NULL,
    callsign TEXT,
    balance  INTEGER,
    summary  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS carrier_capi_cmdr ON carrier_capi(cmdr, id);
"""

DERIVED_TABLES = ["files", "commanders", "state", "ledger", "earnings", "sessions",
                  "missions", "colony_depots", "colony_given", "kills", "vouchers", "ships", "carrier", "carrier_ledger", "carrier_orders"]


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init(path: Path, force_rebuild: bool = False) -> bool:
    """Create tables. Returns True if the derived data was (re)built from scratch."""
    conn = connect(path)
    with conn:
        conn.executescript(KEPT_SCHEMA)
        conn.execute("DROP TABLE IF EXISTS outbox")      # left over from the 0.7-0.9 Inara/EDSM sender, which is gone
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        current = int(row["value"]) if row else None
        rebuilt = False
        if force_rebuild or current != SCHEMA_VERSION:
            for t in DERIVED_TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {t}")
            conn.execute("DELETE FROM meta WHERE key LIKE 'kill_weight:%'")   # learned again while re-reading
            rebuilt = True
        conn.executescript(DERIVED_SCHEMA)
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                     (str(SCHEMA_VERSION),))
    conn.close()
    return rebuilt


class Database:
    """Hands out one connection per thread (SQLite likes it that way)."""

    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = connect(self.path)
            self._local.conn = c
        return c
