"""A tiny local web server: serves the dashboard page and a JSON API for it.

It only listens on 127.0.0.1 by default, so nothing outside your PC can reach it.
"""
from __future__ import annotations

import json
import logging
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import threading
import time

from . import carriercalc, colonisation, commodities, edsm as edsm_mod, planner, eddn, eventlog, pricebook, queries, shipdata
from .features.missions import calibrate

from . import __version__

log = logging.getLogger(__name__)
WEB_DIR = Path(__file__).parent / "web"


class App:
    def __init__(self, db, ingestor, livefiles, overlay=None):
        self.mode = "standalone"           # "plugin" when running inside EDMarketConnector
        self.edsm = edsm_mod.EdsmClient(__version__)            # planner lookups, only when switched on
        self.raven = colonisation.RavenClient(__version__)     # read-only Raven Colonial lookups, only when switched on
        self.edmc: dict = {}               # what the plugin knows about EDMC (version, whether carrier data has arrived)
        from .overlaystate import OverlayState
        self.overlay = overlay or OverlayState()
        self.eddn = None                   # the EDDN listener (eddn.py), set by Core
        self.set_eddn = None
        self.discord = None                # the Discord updater (autopost.py), set by Core
        self.replay = None                 # a journal replay for trying the overlay (replay.py), made on first use
        self.quit_with_browser = True
        self.config_path = None            # set by __main__ so the Settings page can save the choice
        self.db = db
        self.ingestor = ingestor
        self.livefiles = livefiles
        self.overlay.livefiles = livefiles
        # Open browser tabs, so the program can quit when the last one closes (see watch_tabs).
        self.tabs: dict[str, float] = {}
        self.tabs_lock = threading.Lock()
        self.ever_seen_tab = False
        self.last_tab_gone = 0.0
        self.epoch = 0                     # counts settings changes, so cached answers are never older than the last one
        self.cache: dict = {}              # (path, query, cmdr, versions, time slice) -> the JSON already worked out
        self.cache_lock = threading.Lock()

    def bump(self) -> None:
        """Something the pages show changed without a journal event (a setting, a tracked trade): refresh them all."""
        self.epoch += 1
        self.ingestor.progress.version += 1

    def tab_alive(self, tab_id: str) -> None:
        with self.tabs_lock:
            self.tabs[tab_id] = time.monotonic()
            self.ever_seen_tab = True

    def tab_gone(self, tab_id: str) -> None:
        with self.tabs_lock:
            self.tabs.pop(tab_id, None)
            self.last_tab_gone = time.monotonic()

    def should_quit(self, now: float, grace: float, stale: float) -> bool:
        """True once every tab we ever saw has closed (or stopped answering) for `grace` seconds.

        A tab that said goodbye is gone at once; one that just went quiet (browser crashed,
        laptop slept) is dropped after `stale` seconds. The grace period lets a page reload.
        """
        with self.tabs_lock:
            for k in [k for k, t in self.tabs.items() if now - t > stale]:
                del self.tabs[k]
                self.last_tab_gone = now
            return self.ever_seen_tab and not self.tabs and now - self.last_tab_gone > grace

    def pick_cmdr(self, qs: dict) -> tuple[str | None, bool]:
        current = self.ingestor.progress.current_cmdr
        cmdr = (qs.get("cmdr") or [None])[0] or current
        return cmdr, cmdr == current


# Answers that cost a database sweep and only change when the journal, a setting, or the clock (for "now") does:
# they are kept for a few seconds (and never past a journal event or a settings change).
CACHE_SECONDS = {"/api/live": 3, "/api/money": 5, "/api/ledger/series": 10, "/api/combat/series": 10, "/api/combat/window": 10,
                 "/api/missions": 5, "/api/massacre": 5, "/api/ships": 10}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "EDSlipstream"

        def log_message(self, fmt, *args):      # keep the console quiet
            log.debug("%s - " + fmt, self.address_string(), *args)

        # ---------------------------------------------------------- helpers
        def _json(self, obj, status=200):
            body = json.dumps(obj, default=str).encode()
            ck = getattr(self, "_ckey", None)
            if ck is not None and status == 200:
                with app.cache_lock:
                    if len(app.cache) > 64:
                        app.cache.clear()
                    app.cache[ck] = body
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _text(self, body: str, ctype: str, status=200, extra: dict | None = None):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _ship_export(self, conn, cmdr, kind: str, ship_id: int, download: bool):
            row = conn.execute("SELECT * FROM ships WHERE cmdr=? AND ship_id=? AND sold=0",
                               (cmdr or "", ship_id)).fetchone()
            if not row or not row["loadout"]:
                return self._text("This ship has no saved loadout yet. Switch to it in the shipyard (or fly it) "
                                  "and the game will write one.", "text/plain; charset=utf-8", 404)
            title = " ".join(x for x in (row["ship_type"], row["ship_name"]) if x) or "ship"
            if kind == "coriolis":
                self.send_response(302)
                self.send_header("Location", shipdata.coriolis_url(row["loadout"]))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            if kind == "edsy":
                return self._text(shipdata.edsy_post_page(row["loadout"], title), "text/html; charset=utf-8")
            extra = {}
            if download:
                safe = re.sub(r"[^A-Za-z0-9._ -]+", "", title).strip() or "loadout"
                extra["Content-Disposition"] = f'attachment; filename="{safe}.json"'
            return self._text(shipdata.loadout_json(row["loadout"]), "application/json; charset=utf-8", 200, extra)

        def _local_only(self, need_header: bool = False) -> bool:
            """Connection settings may only be changed from this PC, by this program's own page.
            (Loopback address + a Host we recognise stops a web page on the internet, or another device on
            your network, from reaching in; the header stops other sites from posting to us.)"""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
            ok = self.client_address[0] in ("127.0.0.1", "::1") and host in ("localhost", "127.0.0.1", "::1")
            if need_header:
                ok = ok and self.headers.get("X-EDLB") == "1" and "json" in (self.headers.get("Content-Type") or "")
            return ok

        def _carrier_get(self, path, qs, conn, cmdr, is_current):
            def one(name):
                return (qs.get(name) or [None])[0]
            cid = int(one("carrier")) if (one("carrier") or "").isdigit() else None
            if path == "/api/carrier/calc":
                return self._json(self._calc_payload(conn, queries.carrier_calc_saved(conn), cmdr))
            if path == "/api/discord/status":
                return self._json(self._discord_status())
            if path == "/api/trade/track":
                return self._json({"track": queries.trade_track(conn)})
            if path == "/api/colony":
                return self._json(self._colony(conn, cmdr))
            if path == "/api/colony/plan":
                return self._json(self._plan(conn, cmdr, qs))
            if path == "/api/colony/raven":
                on = (conn.execute("SELECT value FROM meta WHERE key='raven_link'").fetchone() or [""])[0]
                sa, mk = one("system"), one("market")
                if not on:
                    return self._json({"state": "off"})
                if not (sa and mk and sa.isdigit() and mk.isdigit()):
                    return self._json({"error": "need system and market"}, 400)
                return self._json(app.raven.lookup(int(sa), int(mk), force=one("force") == "1"))
            if path.startswith(("/api/eddn/", "/api/trade/")):
                return self._eddn_get(path, qs, conn, cmdr)
            if path == "/api/carrier/market":
                row = conn.execute("""SELECT market_id FROM market_prices WHERE LOWER(station)=LOWER(?)
                                      AND (?='' OR LOWER(system)=LOWER(?)) ORDER BY ts DESC LIMIT 1""",
                                   (one("station") or "", one("system") or "", one("system") or "")).fetchone()
                if not row:
                    return self._json({"found": False})
                return self._json({"found": True, "prices": pricebook.prices(conn, row[0])})
            if not cmdr:
                return self._json({"carrier": None, "carriers": [], "n": 0, "entries": []})
            if path == "/api/carrier":
                info = queries.carrier_info(conn, cmdr, cid)
                info["station"] = queries.carrier_station(info.get("carrier"), app.livefiles)
                return self._json(info)
            if path == "/api/carrier/series":
                return self._json(queries.carrier_series(conn, cmdr, is_current, cid))
            return self._json(queries.carrier_window(conn, cmdr, one("from") or "0000", one("to") or "9999", cid))

        def _near(self, conn, qs, cmdr):
            """{"pos", "radius", "system"} for the "near" and "ly" query values (default: where you are now), or None."""
            one = lambda n: (qs.get(n) or [""])[0]
            system = one("near") or (queries.commander(conn, cmdr) or {}).get("system") if cmdr or one("near") else one("near")
            try:
                ly = float(one("ly") or 0)
            except ValueError:
                ly = 0.0
            pos = eddn.coords(conn, system) if system else None
            return {"pos": pos, "radius": ly, "system": system} if pos and ly > 0 else None

        def _eddn_get(self, path, qs, conn, cmdr):
            one = lambda n: (qs.get(n) or [""])[0]
            near = self._near(conn, qs, cmdr)
            if path == "/api/eddn/status":
                return self._json(dict(eddn.summary(conn, app.eddn), enabled=bool(app.eddn and app.eddn.enabled()),
                                       near=near["system"] if near else None))
            if path == "/api/trade/routes":
                return self._json(self._routes(conn, qs, cmdr))
            if path == "/api/eddn/ranking":
                return self._json({"near": near["system"] if near else None, "items": eddn.ranking(conn, near)})
            if path == "/api/eddn/options":
                return self._json(eddn.options(conn, one("commodity"), near))
            if path == "/api/eddn/pair":
                return self._json({"items": eddn.pair(conn, (one("buy_station"), one("buy_system")), (one("sell_station"), one("sell_system")))})
            return self._json({"error": "not found"}, 404)

        def _routes(self, conn, qs, cmdr):
            """Solo trade routes for one of your ships: the best hauler unless you pick another."""
            one = lambda n: (qs.get(n) or [""])[0]
            num = lambda n, d: float(one(n)) if one(n).replace(".", "", 1).isdigit() else d
            c = (queries.commander(conn, cmdr) or {}) if cmdr else {}
            fleet = queries.fleet(conn, cmdr)["ships"] if cmdr else []
            haulers = [x for x in fleet if x.get("cargo")]
            best = max(haulers, key=lambda x: (x["cargo"], x.get("jump_range") or 0), default=None)
            picked = next((x for x in haulers if str(x["ship_id"]) == one("ship")), None)
            ship = picked or best or {}
            cargo = int(num("cargo", ship.get("cargo") or c.get("cargo_capacity") or 0))
            laden = lambda sh, cap: shipdata.laden_range(sh.get("jump_range"), sh.get("unladen_mass"), sh.get("fuel_main"), cap) if sh else None
            rng = num("range", laden(ship, cargo) or 0) or None      # the laden range for the hold in use, unless typed in
            pad = ship.get("pad") or "M"
            near = self._near(conn, dict(qs, ly=[str(num("ly", 60))]), cmdr)
            system = one("near") or c.get("system")
            known = bool(near) or not system             # no idea where you are at all: look everywhere
            items = eddn.routes(conn, near, cargo, num("hop", 40), rng, sort=one("sort") or "total", pad=pad) if known else []
            return {"near": near["system"] if near else system, "known": known, "cargo": cargo, "jump_range": rng, "empty_range": ship.get("jump_range"), "pad": pad,
                    "ship_id": ship.get("ship_id"), "best_id": best["ship_id"] if best else None,
                    "ships": [{"id": x["ship_id"], "name": x.get("name") or x.get("type"), "type": x.get("type"), "cargo": x["cargo"],
                               "jump_range": laden(x, x["cargo"]), "empty_range": x.get("jump_range"), "pad": x.get("pad")} for x in sorted(haulers, key=lambda x: -x["cargo"])],
                    "items": items, "status": eddn.summary(conn, app.eddn), "tracked": queries.trade_track(conn)}

        def _colony(self, conn, cmdr):
            row = conn.execute("SELECT value FROM meta WHERE key='colony_system'").fetchone()
            chosen = row["value"] if row and row["value"] else None
            link = bool((conn.execute("SELECT value FROM meta WHERE key='raven_link'").fetchone() or [""])[0])
            data = queries.colony(conn, cmdr, chosen) if cmdr else {"system": chosen, "systems": [], "depots": [], "cargo": 0, "here": None}
            if not chosen and data["systems"]:           # nothing chosen yet: the most recent build you saw
                data = queries.colony(conn, cmdr, data["systems"][0])
                data["suggested"] = True
            edsm_on = bool((conn.execute("SELECT value FROM meta WHERE key='plan_edsm'").fetchone() or [""])[0])
            return dict(data, chosen=chosen, link=link, edsm_on=edsm_on, site=colonisation.SITE)

        def _plan(self, conn, cmdr, qs):
            one = lambda n: ((qs.get(n) or [""])[0] or "").strip()
            meta = lambda k: (conn.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone() or [""])[0]
            use_edsm = bool(meta("plan_edsm"))
            here = ((queries.commander(conn, cmdr) or {}).get("system") if cmdr else None)
            start = one("start")[:80] or meta("plan_start") or here or ""
            if not start:
                return {"error": "no_start", "edsm_on": use_edsm}
            try:
                ly = min(30.0, max(5.0, float(one("ly") or 15)))
            except ValueError:
                ly = 15.0
            goal = one("goal") if one("goal") in dict(planner.GOALS) else "all"
            client = app.edsm if use_edsm and one("edsm") == "1" else None
            out = planner.plan(conn, start, ly, goal, client, fetch=6 if client else 0)   # EDSM answers are slow: do not hold the journal reader up
            c = planner.coords(conn, start)
            with app.ingestor.lock:
                with conn:
                    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('plan_start', ?)", (start,))
                    if c:
                        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('plan_anchor', ?)", (json.dumps(list(c)),))
            out["edsm_on"] = use_edsm
            out["here"] = here
            out["sources"] = {r["source"]: r["n"] for r in conn.execute("SELECT source, COUNT(DISTINCT system) n FROM bodies GROUP BY source")}
            return out

        def _discord_status(self):
            from . import autopost
            cfg = (app.discord.get() if app.discord else {}) or {}
            st = app.discord.status if app.discord else {}
            return {"connected": autopost.valid_url(cfg.get("url")), "where": autopost.mask(cfg.get("url")),
                    "auto": bool(cfg.get("auto", True)), "has_message": bool(cfg.get("message_id")), "status": st}

        def _calc_payload(self, conn, params, cmdr=None):
            info = queries.carrier_info(conn, cmdr) if cmdr else {}
            sp = carriercalc.space(info.get("carrier"), info.get("frontier"))
            out = carriercalc.calculate(params, sp, queries.carrier_actual_saved(conn))
            car = info.get("carrier") or {}
            fr = info.get("frontier")
            out["instructions"] = carriercalc.instructions(
                out, {"system": car.get("system") or (fr or {}).get("system"), "jump_to": car.get("jump_to")}, fr)
            out["states"] = carriercalc.STATES
            out["stations"] = pricebook.stations(conn)
            out["commodity_names"] = commodities.names()
            return out

        def _static(self, rel: str):
            path = (WEB_DIR / rel).resolve()
            if WEB_DIR.resolve() not in path.parents or not path.is_file():
                return self._json({"error": "not found"}, 404)
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        # ---------------------------------------------------------- routes
        def do_GET(self):
            self._ckey = None
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            conn = app.db.conn
            try:
                if u.path in ("/", "/index.html"):
                    return self._static("index.html")
                if u.path.startswith("/static/"):
                    return self._static(u.path[len("/static/"):])
                if u.path == "/api/version":
                    # ledger_version changes only when a ledger or earnings row is added, so the
                    # Ledger tab can refresh on real money movement instead of every journal line.
                    led = conn.execute("SELECT (SELECT COALESCE(MAX(id), 0) FROM ledger), "
                                       "(SELECT COALESCE(MAX(id), 0) FROM earnings)").fetchone()
                    car = "%s:%s" % (conn.execute("SELECT COALESCE(MAX(id), 0) FROM carrier_ledger").fetchone()[0],
                                     conn.execute("SELECT COALESCE(MAX(id), 0) FROM carrier_capi").fetchone()[0])
                    return self._json({"version": app.ingestor.progress.version,
                                       "journal_version": app.ingestor.progress.journal_version,
                                       "ledger_version": f"{led[0]}:{led[1]}",
                                       "carrier_version": car})
                if u.path == "/api/log/meta":
                    return self._json(dict(eventlog.meta(), saved=eventlog.load_filters(conn)))
                cmdr, is_current = app.pick_cmdr(qs)
                secs = CACHE_SECONDS.get(u.path)
                if secs:
                    pr = app.ingestor.progress
                    self._ckey = (u.path, u.query, cmdr, pr.version, pr.journal_version, app.epoch, int(time.time() / secs))
                    with app.cache_lock:
                        hit = app.cache.get(self._ckey)
                    if hit is not None:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(hit)))
                        self.end_headers()
                        self.wfile.write(hit)
                        return
                if u.path == "/api/overlay":
                    snap = app.overlay.snapshot(conn, cmdr, is_current)
                    rp = app.replay.lines_for(app.overlay.cfg) if app.replay else None
                    if rp:                       # a replay is running: show its popups instead of live play
                        snap.update(lines=rp["lines"], diagram=rp["diagram"], replaying=True)
                    return self._json(snap)
                if u.path == "/api/replay":
                    from . import replay as rpl
                    return self._json(dict((app.replay.status() if app.replay else {"active": False, "running": False}),
                                           files=rpl.list_journals(app.ingestor.journal_dir)))
                if u.path == "/api/live":
                    return self._json(queries.live(conn, cmdr, app.livefiles, app.ingestor.progress, is_current))
                if u.path == "/api/log":
                    def num(name):
                        v = (qs.get(name) or [None])[0]
                        return int(v) if v not in (None, "") else None
                    if not cmdr:
                        return self._json({"rows": [], "last_id": 0, "has_older": False, "cmdr": None})
                    out = eventlog.recent(conn, cmdr, after=num("after"), before=num("before"),
                                          limit=num("limit") or 400)
                    return self._json(dict(out, cmdr=cmdr))
                if u.path == "/api/ships":
                    return self._json(queries.fleet(conn, cmdr) if cmdr else {"ships": [], "total_value": 0, "no_loadout": 0})
                m = re.fullmatch(r"/api/ships/(\d+)", u.path)
                if m:
                    sid = int(m.group(1))
                    flown = is_current and (queries.commander(conn, cmdr) or {}).get("ship_id") == sid
                    d = queries.ship_detail(conn, cmdr, sid, app.livefiles.get("ModulesInfo.json") if flown else None) if cmdr else None
                    return self._json({"ship": d})
                m = re.fullmatch(r"/api/ships/(\d+)/loadout\.json", u.path)
                if m:
                    return self._ship_export(conn, cmdr, "json", int(m.group(1)), (qs.get("download") or ["0"])[0] == "1")
                m = re.fullmatch(r"/export/(coriolis|edsy)/(\d+)", u.path)
                if m:
                    return self._ship_export(conn, cmdr, m.group(1), int(m.group(2)), False)
                if u.path == "/api/massacre":
                    return self._json(queries.massacre(conn, cmdr) if cmdr else {"stacks": []})
                if u.path == "/api/missions":
                    ended = (qs.get("ended") or ["0"])[0] == "1"
                    return self._json({"missions": queries.mission_list(conn, cmdr, ended) if cmdr else []})
                if u.path == "/api/about":
                    last = conn.execute("SELECT ts FROM carrier_capi WHERE cmdr=? ORDER BY id DESC LIMIT 1", (cmdr,)).fetchone() if cmdr else None
                    return self._json({"mode": app.mode, "version": __version__, "edmc": app.edmc,
                                       "general": {"quit_with_browser": app.quit_with_browser},
                                       "carrier_reading": last[0] if last else None, "cmdr": cmdr})
                if u.path in ("/api/carrier", "/api/carrier/series", "/api/carrier/window", "/api/carrier/calc",
                              "/api/carrier/market", "/api/discord/status", "/api/colony", "/api/colony/raven", "/api/colony/plan") or u.path.startswith(("/api/eddn/", "/api/trade/")):
                    return self._carrier_get(u.path, qs, conn, cmdr, is_current)
                if u.path == "/api/money":
                    try:
                        hours = min(168.0, max(0.25, float((qs.get("hours") or ["6"])[0])))
                    except ValueError:
                        hours = 6.0
                    return self._json(queries.money_live(conn, cmdr, hours) if cmdr else {"points": []})
                if u.path == "/api/ledger/series":
                    return self._json(queries.ledger_series(conn, cmdr, is_current) if cmdr else {"n": 0})
                if u.path == "/api/combat/series":
                    return self._json(queries.combat_series(conn, cmdr, is_current) if cmdr else {"n": 0})
                if u.path == "/api/combat/window":
                    start = (qs.get("from") or ["0000"])[0]
                    end = (qs.get("to") or ["9999"])[0]
                    return self._json(queries.combat_window(conn, cmdr, start, end) if cmdr else {})
                if u.path == "/api/ledger/window":
                    start = (qs.get("from") or ["0000"])[0]
                    end = (qs.get("to") or ["9999"])[0]
                    return self._json(queries.ledger_window(conn, cmdr, start, end) if cmdr else {})
                return self._json({"error": "not found"}, 404)
            except Exception as e:      # never let one bad request kill the server
                log.exception("GET %s failed", self.path)
                return self._json({"error": str(e)}, 500)

        def do_POST(self):
            self._ckey = None
            u = urlparse(self.path)
            qs = parse_qs(u.query)
            if u.path in ("/api/heartbeat", "/api/bye"):
                tab_id = (qs.get("id") or [""])[0][:64]
                if tab_id:
                    (app.tab_alive if u.path == "/api/heartbeat" else app.tab_gone)(tab_id)
                self.send_response(204)
                self.send_header("Content-Length", "0")
                return self.end_headers()
            m = re.fullmatch(r"/api/missions/(\d+)/progress", u.path)
            if u.path == "/api/replay":
                if not self._local_only(need_header=True):
                    return self._json({"error": "Replays can only be started from the PC running ED Slipstream."}, 403)
                try:
                    from . import replay as rpl
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    if body.get("action") == "stop":
                        if app.replay:
                            app.replay.stop()
                    else:
                        if not app.ingestor.journal_dir:
                            return self._json({"error": "No journal folder is set."}, 400)
                        if app.replay is None:
                            app.replay = rpl.Replay(app.ingestor.journal_dir, app.overlay.cfg)
                        app.replay.start(str(body.get("file") or ""), float(body.get("speed") or 5), float(body.get("skip") or 0), app.overlay.cfg)
                    return self._json(dict(app.replay.status() if app.replay else {}, ok=True))
                except (ValueError, TypeError) as e:
                    return self._json({"error": f"bad request: {e}"}, 400)
            if u.path == "/api/settings/overlay":
                if not self._local_only(need_header=True):
                    return self._json({"error": "Settings can only be changed from the PC running ED Slipstream."}, 403)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    return self._json({"ok": True, "settings": app.overlay.update(json.loads(self.rfile.read(length) or b"{}"))})
                except (ValueError, TypeError) as e:
                    return self._json({"error": f"bad request: {e}"}, 400)
            if u.path == "/api/settings/eddn":
                if not self._local_only(need_header=True):
                    return self._json({"error": "Settings can only be changed from the PC running ED Slipstream."}, 403)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    on = bool(json.loads(self.rfile.read(length) or b"{}").get("enabled"))
                    if app.set_eddn:
                        app.set_eddn(on)
                    return self._json({"ok": True, "enabled": on})
                except (ValueError, TypeError) as e:
                    return self._json({"error": f"bad request: {e}"}, 400)
            if u.path == "/api/trade/track":
                if not self._local_only(need_header=True):
                    return self._json({"error": "Settings can only be changed from the PC running ED Slipstream."}, 403)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    t = body.get("track") if isinstance(body.get("track"), dict) else None
                    value = ""
                    if t and not body.get("clear"):
                        text = lambda k: str(t.get(k) or "").strip()[:80]
                        num = lambda k: max(0, int(t.get(k) or 0)) if isinstance(t.get(k), (int, float)) else 0
                        keep = {"commodity": text("commodity"), "from_station": text("from_station"), "from_system": text("from_system"),
                                "to_station": text("to_station"), "to_system": text("to_system"), "units": num("units"),
                                "buy": num("buy"), "sell": num("sell"), "at": time.time()}
                        if not (keep["commodity"] and keep["from_station"] and keep["to_station"]):
                            return self._json({"error": "a trade needs an item and two stations"}, 400)
                        value = json.dumps(keep)
                    with app.ingestor.lock:
                        with app.db.conn as c:
                            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('trade_track', ?)", (value,))
                    app.bump()
                    return self._json({"ok": True, "track": json.loads(value) if value else None})
                except (ValueError, TypeError) as e:
                    return self._json({"error": f"bad request: {e}"}, 400)
            if u.path == "/api/settings/rate":
                if not self._local_only(need_header=True):
                    return self._json({"error": "Settings can only be changed from the PC running ED Slipstream."}, 403)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    scope = "session" if body.get("scope") == "session" else "recent"
                    with app.ingestor.lock:
                        with app.db.conn as c:
                            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('rate_scope', ?)", (scope,))
                    app.bump()
                    return self._json({"ok": True, "scope": scope})
                except (ValueError, TypeError) as e:
                    return self._json({"error": f"bad request: {e}"}, 400)
            if u.path == "/api/settings/colony":
                if not self._local_only(need_header=True):
                    return self._json({"error": "Settings can only be changed from the PC running ED Slipstream."}, 403)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    with app.ingestor.lock:
                        with app.db.conn as c:
                            if "system" in body:
                                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('colony_system', ?)",
                                          (str(body.get("system") or "").strip()[:80],))
                            if "plan_edsm" in body:
                                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('plan_edsm', ?)", ("1" if body["plan_edsm"] else "",))
                            if "link" in body:
                                c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('raven_link', ?)", ("1" if body["link"] else "",))
                    return self._json({"ok": True})
                except (ValueError, TypeError) as e:
                    return self._json({"error": f"bad request: {e}"}, 400)
            if u.path == "/api/settings/discord":
                if not self._local_only(need_header=True):
                    return self._json({"error": "Settings can only be changed from the PC running ED Slipstream."}, 403)
                try:
                    from . import autopost
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    cfg = dict((app.discord.get() if app.discord else {}) or {})
                    if "url" in body:
                        url = str(body["url"] or "").strip()
                        if url and not autopost.valid_url(url):
                            return self._json({"ok": False, "error": "That does not look like a Discord webhook URL. It starts https://discord.com/api/webhooks/ ..."}, 400)
                        if url != cfg.get("url"):
                            cfg.update(url=url, message_id="", last="")       # a different channel: a new message
                    if "auto" in body:
                        cfg["auto"] = bool(body["auto"])
                    if app.discord:
                        app.discord.put(cfg)
                        action = body.get("action")
                        if action == "disconnect":
                            app.discord.put({"url": "", "message_id": "", "last": "", "auto": cfg.get("auto", True)})
                        elif action in ("send", "new"):
                            app.discord.tick(force=True, new=action == "new")
                        else:
                            app.discord.poke()
                    return self._json(dict(self._discord_status(), ok=True))
                except (ValueError, TypeError) as e:
                    return self._json({"error": f"bad request: {e}"}, 400)
            if u.path == "/api/settings/general":
                if not self._local_only(need_header=True):
                    return self._json({"error": "Settings can only be changed from the PC running ED Slipstream."}, 403)
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    app.quit_with_browser = bool(body.get("quit_with_browser"))
                    if app.config_path:
                        from . import config as _cfg
                        c = _cfg.load_config()
                        c["exit_when_browser_closes"] = app.quit_with_browser
                        _cfg.save_config(c)
                    return self._json({"ok": True})
                except (ValueError, TypeError) as e:
                    return self._json({"error": f"bad request: {e}"}, 400)
            if not m and u.path not in ("/api/log/filters", "/api/carrier/calc"):
                return self._json({"error": "not found"}, 404)
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if u.path == "/api/carrier/calc":
                    params = carriercalc.clean(body)
                    with app.ingestor.lock:
                        conn = app.db.conn
                        with conn:
                            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('carrier_calc', ?)",
                                         (json.dumps(params),))
                    return self._json(self._calc_payload(app.db.conn, params, app.ingestor.progress.current_cmdr))
                if u.path == "/api/log/filters":
                    with app.ingestor.lock:
                        if isinstance(body, dict) and body.get("reset"):
                            eventlog.clear_filters(app.db.conn)
                            return self._json({"ok": True, "saved": None})
                        return self._json({"ok": True, "saved": eventlog.save_filters(app.db.conn, body)})
                with app.ingestor.lock:
                    calibrate(app.db.conn, int(m.group(1)), int(body["progress"]))
                app.ingestor.progress.version += 1
                return self._json({"ok": True})
            except (KeyError, ValueError, TypeError) as e:
                return self._json({"error": f"bad request: {e}"}, 400)

    return Handler


def serve(app: App, host: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    return httpd
