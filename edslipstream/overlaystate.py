"""What the on-screen overlay shows, and its settings.

The overlay is a separate little window (see overlay.py) and/or a floating panel in the web page. Both just
ask `/api/overlay` for ready-made lines. Nothing here touches the game: the only inputs are the journal
files the game already writes (the same ones the rest of ED Slipstream reads).
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import timezone

from . import padshapes, queries

TARGET_TTL = 45          # seconds a scanned target's bounty stays up
MISSION_TTL = 25         # seconds mission progress stays up after a kill or a mission event
DIED_TTL = 90
SCAN_MATCH = 600        # a kill within this many seconds of scanning a ship of that kind counts as that pilot
ROTATE_S = 2.5            # seconds each member of a group is shown in turn while arranging
KILL_TTL = 20            # seconds a collected reward stays up
PREVIEW_SECONDS = 600     # a sample stays up until you turn it off (or this long, in case you forget)
MODES = ("off", "app", "game", "both")
MISSION_CAP = 20          # the game lets you hold 20 missions at once
# The things the overlay can show. Each is its own little panel that you can place anywhere inside the main overlay frame,
# with its own size, see-through level and display mode:
#   off     never
#   always  shown whenever there is something to show
#   popup   appears when something happens, then fades out
#   with    (earnings per hour only) added to the end of the other popups
WIDGETS = {
    "pad":         {"label": "Landing pad",                   "modes": ("off", "always"),                   "mode": "always"},
    "scan":        {"label": "Scan: pilot, ship and bounty",  "modes": ("off", "popup"),                    "mode": "popup"},
    "kill":        {"label": "Kill: reward collected",        "modes": ("off", "popup"),                    "mode": "popup"},
    "missionkill": {"label": "Mission kill",                  "modes": ("off", "popup"),                    "mode": "popup"},
    "session":     {"label": "Pending vouchers",              "modes": ("off", "popup", "always"),          "mode": "always"},
    "rate":        {"label": "Earnings per hour",             "modes": ("off", "with", "popup", "always"),  "mode": "with"},
    "missions":    {"label": "Mission progress and estimate", "modes": ("off", "popup", "always"),          "mode": "popup"},
    "massacre":    {"label": "Massacre stacks",               "modes": ("off", "popup", "always"),          "mode": "always"},
    "trade":       {"label": "Trade: destination, item, buy/sell", "modes": ("off", "popup", "always"),      "mode": "popup"},
    "cargo":       {"label": "Cargo hold",                    "modes": ("off", "popup", "always"),          "mode": "popup"},
    "cargomission": {"label": "Cargo missions progress",      "modes": ("off", "popup", "always"),          "mode": "popup"},
}
# How long a popup stays up (seconds) unless the line item says otherwise; the item's own "secs" (3 to 600) wins.
SECS = {"scan": TARGET_TTL, "kill": KILL_TTL, "missionkill": KILL_TTL + 5, "session": MISSION_TTL, "rate": MISSION_TTL,
        "missions": MISSION_TTL, "massacre": MISSION_TTL, "trade": 30, "cargo": 20, "cargomission": 30}
SHOW = tuple(WIDGETS)          # kept for older code that lists them
MASSACRE_WHEN = ("stations", "docked", "always")   # at your stacking stations / whenever docked / all the time

STYLES = ("normal", "notification", "unmanaged")   # Linux window kind: always-on-top, above even other always-on-top windows, or ignored by the desktop
ANCHORS = ("game", "screen")                       # position counts from the game window, or from the top-left of the desktop
FRAME_DEFAULT = {"x": 40, "y": 120, "w": 360, "h": 520}
FRAME_MIN = (160, 80)

DEFAULTS = {"mode": "off", "style": "normal", "anchor": "game", "always": False, "massacre_when": "docked",
            "app_x": None, "app_y": None,
            "frame": dict(FRAME_DEFAULT),
            # id -> {"name", "on", fx, fy, scale, opacity, "items": [{"w": widget, "mode": mode}, ...]}. The widgets (the bubbles) are a fixed list;
            # putting one in a group makes a line item there with its own mode, and the same widget may be in several groups. A group is one block on
            # the screen: its place (fx, fy: 0 = left/top edge of the frame, 1 = right/bottom edge, None = stacked from the top), size, see-through
            # level and on/off switch are shared by its items. There is always at least one group ("Default").
            "groups": {}}


def _migrate(raw: dict) -> dict:
    """Settings saved before 1.7 had one box with on/off ticks; turn them into the per-widget form."""
    if "widgets" in raw or not any(k in raw for k in ("show", "x", "y", "scale", "opacity")):
        return raw
    raw = dict(raw)
    show = raw.get("show") if isinstance(raw.get("show"), dict) else {}
    on = lambda k, d=True: bool(show.get(k, d))
    modes = {"pad": on("pad"), "scan": on("bounty"), "kill": on("kill"), "missionkill": on("mission"), "session": on("session"),
             "missions": on("mission"), "massacre": on("massacre")}
    w = {k: {"mode": WIDGETS[k]["mode"] if v else "off"} for k, v in modes.items()}
    w["rate"] = {"mode": "always" if on("rate_always", False) else "with" if on("rate") else "off"}
    for k in w:
        if isinstance(raw.get("scale"), (int, float)):
            w[k]["scale"] = raw["scale"]
        if isinstance(raw.get("opacity"), (int, float)):
            w[k]["opacity"] = raw["opacity"]
    raw["widgets"] = w
    frame = {}
    for src, dst in (("x", "x"), ("y", "y")):
        if isinstance(raw.get(src), (int, float)) and not isinstance(raw.get(src), bool):
            frame[dst] = raw[src]
    raw["frame"] = frame
    return raw


def _legacy_groups(raw: dict) -> dict:
    """1.7 and 1.8 kept one place/mode per widget (and for 1.8 an optional group). Now a group holds line items: the widgets that were
    switched on move into the group they were in, or into a Default group."""
    w = raw.get("widgets")
    if not isinstance(w, dict) or any(isinstance(g, dict) and "items" in g for g in (raw.get("groups") or {}).values()):
        return raw
    raw = dict(raw)
    groups = {k: dict(v) for k, v in (raw.get("groups") or {}).items() if isinstance(v, dict)}
    for g in groups.values():
        g["items"] = []
    for k, spec in WIDGETS.items():
        r = w.get(k) if isinstance(w.get(k), dict) else {}
        mode = r.get("mode") if r.get("mode") in spec["modes"] else spec["mode"]
        if mode == "off":
            continue
        gid = r.get("group") if r.get("group") in groups else None
        if gid is None:
            groups.setdefault("g1", {"name": "Default", "items": []})["items"].append({"w": k, "mode": mode})
        else:
            groups[gid]["items"].append({"w": k, "mode": mode})
    raw["groups"] = groups
    raw.pop("widgets", None)
    return raw


def clean(raw: dict | None) -> dict:
    """Settings from disk or from the browser, forced into valid ranges."""
    raw = _legacy_groups(_migrate(raw if isinstance(raw, dict) else {}))
    out = {k: (json.loads(json.dumps(v)) if isinstance(v, (dict, list)) else v) for k, v in DEFAULTS.items()}
    if raw.get("mode") in MODES:
        out["mode"] = raw["mode"]
    if raw.get("style") in STYLES:
        out["style"] = raw["style"]
    if raw.get("anchor") in ANCHORS:
        out["anchor"] = raw["anchor"]
    if raw.get("massacre_when") in MASSACRE_WHEN:
        out["massacre_when"] = raw["massacre_when"]
    for k in ("always",):
        if isinstance(raw.get(k), bool):
            out[k] = raw[k]

    def number(v, lo, hi, as_int=False):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = max(lo, min(hi, v))
            return int(v) if as_int else round(float(v), 2)
        return None

    for k in ("app_x", "app_y"):
        out[k] = None if raw.get(k) is None else number(raw.get(k), 0, 20000, True)
    if isinstance(raw.get("frame"), dict):
        for k, lo, hi in (("x", 0, 20000), ("y", 0, 20000), ("w", FRAME_MIN[0], 4000), ("h", FRAME_MIN[1], 4000)):
            v = number(raw["frame"].get(k), lo, hi, True)
            if v is not None:
                out["frame"][k] = v
    def place_fields(r: dict, o: dict) -> None:
        for pos in ("fx", "fy"):
            if pos in r:
                o[pos] = None if r[pos] is None else number(r[pos], 0.0, 1.0)
        if (o["fx"] is None) != (o["fy"] is None):          # a position is both or neither
            o["fx"] = o["fy"] = None
        for key, lo, hi in (("scale", 0.5, 3.0), ("opacity", 0.1, 1.0)):
            v = number(r.get(key), lo, hi)
            if v is not None:
                o[key] = v

    if isinstance(raw.get("groups"), dict):
        for gid, r in list(raw["groups"].items())[:12]:
            if not (isinstance(gid, str) and re.fullmatch(r"g\d{1,4}", gid) and isinstance(r, dict)):
                continue
            o = {"name": f"Group {gid[1:]}", "on": True, "fx": None, "fy": None, "scale": 1.0, "opacity": 0.85, "items": []}
            if isinstance(r.get("name"), str) and r["name"].strip():
                o["name"] = r["name"].strip()[:30]
            if isinstance(r.get("on"), bool):
                o["on"] = r["on"]
            place_fields(r, o)
            for it in (r.get("items") if isinstance(r.get("items"), list) else []):
                k = it.get("w") if isinstance(it, dict) else None
                if k in WIDGETS and all(x["w"] != k for x in o["items"]):          # a widget at most once in a group
                    m = it.get("mode")
                    item = {"w": k, "mode": m if m in WIDGETS[k]["modes"] and m != "off" else WIDGETS[k]["mode"]}
                    v = number(it.get("secs"), 3, 600, True) if k in SECS else None
                    if v is not None:
                        item["secs"] = v                      # how long this popup stays; absent = the usual
                    o["items"].append(item)
            out["groups"][gid] = o
    if not out["groups"]:           # first start: everything in a Default group
        out["groups"]["g1"] = {"name": "Default", "on": True, "fx": None, "fy": None, "scale": 1.0, "opacity": 0.85,
                               "items": [{"w": k, "mode": v["mode"]} for k, v in WIDGETS.items()]}
    return out


RANK = {"always": 3, "with": 2, "popup": 1}


def union_modes(cfg: dict) -> dict:
    """widget -> its most permissive mode over the groups that are switched on (always, then with, then popup). Widgets in none are absent."""
    out: dict = {}
    for g in cfg["groups"].values():
        if g.get("on", True):
            for it in g["items"]:
                if RANK[it["mode"]] > RANK.get(out.get(it["w"]), 0):
                    out[it["w"]] = it["mode"]
    return out


def flags_from_modes(modes: dict) -> dict:
    """The old on/off view of widget modes (widget -> mode), for the line builder."""
    on = lambda k: modes.get(k, "off") != "off"
    return {"pad": on("pad"), "bounty": on("scan"), "kill": on("kill"), "missionkill": on("missionkill"), "session": on("session"),
            "mission": on("missions"), "massacre": on("massacre"), "rate": modes.get("rate") == "with",
            "rate_always": modes.get("rate") == "always", "rate_popup": modes.get("rate") == "popup",
            "trade": on("trade"), "cargo": on("cargo"), "cargomission": on("cargomission")}


def tk_available() -> tuple[bool, str]:
    import importlib.util
    try:
        ok = importlib.util.find_spec("tkinter") is not None and importlib.util.find_spec("_tkinter") is not None
    except (ImportError, ValueError):
        ok = False
    return ok, "" if ok else "This Python was installed without tkinter, which the in-game overlay window needs."


class OverlayState:
    def __init__(self, cfg: dict | None = None, save=None):
        self.cfg = clean(cfg)
        self._save = save                      # called with the cleaned settings whenever they change
        self.lock = threading.Lock()
        self.target: dict = {}
        self.kill: dict = {}
        self.mission: dict = {}
        self.died: dict = {}
        self.livefiles = None                  # set by the server: the game's own Cargo.json is the freshest word on the hold
        self.haul: dict = {}                   # the last time anything about cargo changed (hold, market, delivery, docking)
        self.moving = False
        self._examples = None
        self.rate_scale = 1.0      # a replay runs faster than real time; its per-hour figures are divided by this
        self.redetect = 0          # bumped by the Re-detect button; the overlay window re-looks for the game when it changes
        self.screen: list = []
        self.preview_until = 0.0
        self.proc = None                       # the overlay window's process, set by the runner in __main__
        self.error: str | None = None          # set by the runner when the overlay window fails to start

    # ------------------------------------------------------------ journal events (live only)
    def listener(self, conn, cmdr: str, e: dict, line: str) -> None:
        ev = e.get("event")
        now = time.time()
        if ev == "ShipTargeted":
            with self.lock:
                if not e.get("TargetLocked"):
                    self.target = {}
                elif (e.get("ScanStage") or 0) >= 3:           # the bounty is only revealed by a full scan
                    self.target = {"cmdr": cmdr, "at": now, "bounty": int(e.get("Bounty") or 0),
                                   "faction": e.get("Faction"), "name": e.get("PilotName_Localised") or e.get("PilotName"),
                                   "ship": e.get("Ship_Localised") or e.get("Ship"), "ship_raw": (e.get("Ship") or "").lower(),
                                   "legal": e.get("LegalStatus")}
        if ev in ("Bounty", "FactionKillBond", "MissionAccepted", "MissionRedirected", "MissionCompleted", "MissionFailed",
                  "MissionAbandoned"):
            with self.lock:
                self.mission = {"cmdr": cmdr, "at": now}          # progress or estimate changed: show it for a moment
        if ev in HAUL_EVENTS:
            with self.lock:
                self.haul = {"cmdr": cmdr, "at": now}
        if ev == "Died":
            with self.lock:
                self.died = {"cmdr": cmdr, "at": now}
        if ev in ("Bounty", "FactionKillBond"):
            reward = e.get("TotalReward") or e.get("Reward")
            if reward:
                with self.lock:
                    self.kill = {"cmdr": cmdr, "at": now, "reward": int(reward), "bond": ev == "FactionKillBond",
                                 "victim": e.get("VictimFaction_Localised") or e.get("VictimFaction")}
                    t = self.target
                    # the pilot we just scanned: the same kind of ship, and a bounty to collect
                    if (ev == "Bounty" and t.get("cmdr") == cmdr and t.get("bounty", 0) > 0 and now - t.get("at", 0) < SCAN_MATCH
                            and t.get("ship_raw") and t["ship_raw"] == (e.get("Target") or "").lower()
                            and (not t.get("faction") or t["faction"] in (e.get("VictimFaction"), e.get("VictimFaction_Localised")))):
                        self.kill["scanned"] = {"name": t.get("name"), "ship": t.get("ship"), "bounty": t["bounty"]}
                        self.target = {}

    # ------------------------------------------------------------ settings
    def update(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        with self.lock:
            merged = json.loads(json.dumps(self.cfg))
            merged.update({k: v for k, v in body.items() if k in DEFAULTS and k not in ("frame", "groups")
                           and not (k == "mode" and v not in MODES) and not (k == "style" and v not in STYLES)
                           and not (k == "anchor" and v not in ANCHORS)})
            if isinstance(body.get("frame"), dict):
                merged["frame"].update(body["frame"])
            if isinstance(body.get("groups"), dict):
                for k, patch in body["groups"].items():
                    if k in merged["groups"] and isinstance(patch, dict):
                        merged["groups"][k].update(patch)
            if body.get("new_group") and len(merged["groups"]) < 12:
                n = 1
                while f"g{n}" in merged["groups"]:
                    n += 1
                merged["groups"][f"g{n}"] = {"name": f"Group {n}", "on": True, "fx": None, "fy": None, "scale": 1.0, "opacity": 0.85, "items": []}
            if isinstance(body.get("delete_group"), str) and body["delete_group"] in merged["groups"] and len(merged["groups"]) > 1:
                del merged["groups"][body["delete_group"]]
            if isinstance(body.get("screen"), list) and len(body["screen"]) == 2:      # reported by the overlay window
                self.screen = [int(v) for v in body["screen"] if isinstance(v, (int, float))][:2]
            if body.get("redetect"):
                self.redetect += 1
            if body.get("reset_position"):
                merged["frame"] = dict(FRAME_DEFAULT)
                merged.update(app_x=None, app_y=None)
            if body.get("reset_layout"):                  # every widget back to being stacked automatically
                for w in merged["groups"].values():
                    w["fx"] = w["fy"] = None
            self.cfg = clean(merged)
            if "moving" in body:
                if body["moving"] and not self.moving:
                    self._examples = None           # arranging starts: the examples are pulled from the journal once, then reused
                self.moving = bool(body["moving"])
            if "preview" in body:
                if body["preview"] and not self.preview_until:
                    self._examples = None
                self.preview_until = time.time() + PREVIEW_SECONDS if body["preview"] else 0.0
            cfg = dict(self.cfg)
        if self._save:
            self._save(cfg)
        return cfg

    # ------------------------------------------------------------ what to draw
    def snapshot(self, conn, cmdr: str | None, is_current: bool, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self.lock:
            cfg, moving, preview = dict(self.cfg), self.moving, now < self.preview_until
            target = dict(self.target) if self.target.get("cmdr") == cmdr else {}
            kill = dict(self.kill) if self.kill.get("cmdr") == cmdr else {}
            mission_at = self.mission.get("at") if self.mission.get("cmdr") == cmdr else None
            died_at = self.died.get("at") if self.died.get("cmdr") == cmdr else None
            haul_at = self.haul.get("at") if self.haul.get("cmdr") == cmdr else None
        dock = None
        sample = preview or moving                  # while placing things, every widget shows an example instead
        live = bool(cmdr and is_current)
        if live:
            row, ts = queries.state(conn, cmdr, "docking")
            t = queries.parse_ts(ts)
            if row and t and queries.utcnow() - t < queries.DOCKING_TTL:
                dock = row
        groups_on = [(gid, g) for gid, g in cfg["groups"].items() if g.get("on", True)]
        lines: list[dict] = []
        diagram = None
        per = None
        if sample:
            um = union_modes(cfg)
            key = (cmdr, tuple(sorted(um.items())))
            if self._examples and self._examples[0] == key:
                lines, diagram = self._examples[1]          # pulled once when arranging began; the same ones are cycled through from then on
            else:
                lines, diagram = build_examples(conn, cmdr, um, flags_from_modes(um), now, dock if live else None)
                self._examples = (key, (lines, diagram))
        else:
            per, memo = {}, {}

            def once(name, fn):                         # what a group needs is worked out once, however many groups ask
                if name not in memo:
                    memo[name] = fn()
                return memo[name]

            def session_now():
                sess = queries.session_bounties(conn, cmdr)
                if sess and self.rate_scale != 1.0:
                    sess = dict(sess, per_hour=(sess.get("per_hour") or 0) / self.rate_scale,
                                potential_per_hour=(sess.get("potential_per_hour") or 0) / self.rate_scale)
                return sess

            def credit_now():
                cr_row, cr_ts = queries.state(conn, cmdr, "kill_credit")
                cr_t = queries.parse_ts(cr_ts)
                return (cr_row, (queries.utcnow() - cr_t).total_seconds()) if cr_row and cr_t else (None, None)

            def cargo_state():
                return queries.cargo_now(conn, cmdr, is_current, self.livefiles)

            def trade_now():
                tr = queries.trade_track(conn)
                return trade_state(tr, once("cargo", cargo_state), queries.commander(conn, cmdr)) if tr else None

            for gid, g in groups_on:
                modes = {it["w"]: it["mode"] for it in g["items"]}
                ttl = {**SECS, **{it["w"]: it["secs"] for it in g["items"] if it.get("secs")}}
                recent = lambda w: any(t and now - t < ttl[w] for t in (kill.get("at"), mission_at))     # something just happened
                show = flags_from_modes(modes)
                session = mission = spread = credit = None
                if live:
                    session = once("session", session_now)
                    cr_row, cr_age = once("credit", credit_now)
                    if cr_row and 0 <= cr_age < ttl["missionkill"]:
                        credit = cr_row
                    if modes.get("massacre") == "always":
                        spread = once("spread", lambda: _massacre_to_show(conn, cmdr, cfg.get("massacre_when", "docked")))
                    elif modes.get("massacre") == "popup" and recent("massacre"):
                        spread = once("spread_all", lambda: _massacre_to_show(conn, cmdr, "always"))
                    if modes.get("missions") == "always" or (modes.get("missions") and mission_at and now - mission_at < ttl["missions"]):
                        mission = once("mission", lambda: queries.mission_summary(conn, cmdr))
                    if died_at and now - died_at < DIED_TTL and session:
                        ld, _ = queries.state(conn, cmdr, "last_death")
                        session = dict(session, died_now=True, died_vouchers=(ld or {}).get("vouchers"))
                    if modes.get("session") == "popup" and not recent("session") and not (session or {}).get("died_now"):
                        show = dict(show, session=False)           # shown only for a moment after something happens
                trade = cargo = cmissions = None
                if live:
                    fresh = lambda w: bool(haul_at and now - haul_at < ttl[w])
                    if modes.get("trade"):
                        ts = once("trade", trade_now)
                        if ts and (modes["trade"] == "always" or fresh("trade") or now - float(ts["track"].get("at") or 0) < ttl["trade"]
                                   or ts["at_from"] or ts["at_to"]):       # docked at either end: shown the whole time
                            trade = ts
                    if modes.get("cargo") and (modes["cargo"] == "always" or fresh("cargo")):
                        cargo = once("cargo", cargo_state)
                    if modes.get("cargomission") and (modes["cargomission"] == "always" or fresh("cargomission")):
                        cm = once("cmissions", lambda: queries.cargo_missions(conn, cmdr, once("cargo", cargo_state)["items"]))
                        cmissions = cm or None
                dia = None
                if show["pad"] and dock and dock.get("pad") is not None:
                    dia = padshapes.for_station(dock.get("station_type"), dock["pad"], dock.get("station") or "")
                gl = build_lines(dock, target, kill, session, show, now, False, False, False, mission, spread, credit, recent("rate"), ttl,
                                 trade, cargo, cmissions)
                per[gid] = (gl, dia)
            seen = set()
            for gl, dia in per.values():
                diagram = diagram or dia
                for l in gl:
                    if (l.get("w"), l["text"]) not in seen:
                        seen.add((l.get("w"), l["text"]))
                        lines.append(l)
        panels = group_panels(lines, diagram, cfg, int(now / ROTATE_S) if sample else None, per)
        if not panels:                                  # nothing to show: a hint, if asked for (or while arranging)
            hint = build_lines(None, {}, {}, None, {}, now, False, moving, cfg["always"])
            if hint:
                lines = lines + hint
                panels = [{"id": "hint", "label": "Hint", "lines": hint, "diagram": None, "target": "groups", "key": "", "members": ["hint"],
                           "place": {"fx": None, "fy": None, "scale": 1.0, "opacity": 0.85}}]
        ok, why = tk_available()
        import os
        return {"diagram": diagram, "settings": cfg, "moving": moving, "preview": preview, "game_available": ok, "game_unavailable_reason": why,
                "redetect": self.redetect, "screen": self.screen, "window_running": bool(self.proc and self.proc.poll() is None),
                "session_type": os.environ.get("XDG_SESSION_TYPE", ""), "error": self.error,
                "lines": lines, "panels": panels, "samples": sample}


def _massacre_to_show(conn, cmdr: str, when: str):
    """The massacre stacks to draw right now, or None: always, whenever docked, or only while docked at a stacking station."""
    spread = queries.massacre_spread(conn, cmdr)
    if not spread:
        return None
    if when == "always":
        return spread
    c = queries.commander(conn, cmdr) or {}
    if not c.get("docked") or not c.get("station"):
        return None
    known = queries.stack_stations(conn, cmdr)
    if when == "docked" or not known or c["station"] in known:         # nothing known yet about where you stack: don't hide it
        return spread
    if c.get("station_faction") and c["station_faction"] in queries.stack_factions(conn, cmdr):
        return spread                  # a station run by a faction that gives you these missions: same board
    return None


def _cr(n: int) -> str:
    return f"{int(n):,} cr"


MAX_GIVERS = 10        # a station holds at most 7 factions, but one stack can span several stations: show every faction up to this

HAUL_EVENTS = ("Cargo", "MarketBuy", "MarketSell", "CargoDepot", "CollectCargo", "EjectCargo", "Docked", "MiningRefined",
               "MissionAccepted", "MissionCompleted", "MissionAbandoned", "MissionFailed")


def _norm(name) -> str:
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


def trade_state(track: dict | None, cargo: dict | None, loc: dict | None) -> dict | None:
    """The tracked trade against what is in the hold and where you are docked: how much is loaded and which end you are at."""
    if not track:
        return None
    want = _norm(track.get("commodity"))
    held = sum(i["count"] for i in (cargo or {}).get("items", []) if _norm(i.get("name")) == want and not i.get("mission"))
    docked = bool(loc and loc.get("docked") and loc.get("station"))
    here = lambda st, sy: docked and _norm(loc["station"]) == _norm(st) and (not sy or not loc.get("system") or _norm(loc["system"]) == _norm(sy))
    return {"track": track, "held": held, "units": int(track.get("units") or 0),
            "at_from": here(track.get("from_station"), track.get("from_system")),
            "at_to": here(track.get("to_station"), track.get("to_system"))}


def bar(text: str, frac: float, tone: str = "info") -> dict:
    return {"kind": "bar", "tone": tone, "text": text, "frac": round(max(0.0, min(1.0, frac)), 3)}


def trade_lines(ts: dict) -> list[dict]:
    t, held, units = ts["track"], ts["held"], ts["units"]
    item = t.get("commodity") or "cargo"
    out = [{"kind": "trade", "tone": "accent", "text": f"Trade · {item}"}]
    frac = (held / units) if units else (1.0 if held else 0.0)
    full = bool(units) and held >= units
    if ts["at_from"]:
        if full:
            out.append({"kind": "trade", "tone": "good", "text": f"Loaded. Next: {t.get('to_station')} · {t.get('to_system')}"})
        else:
            need = max(0, units - held)
            out.append({"kind": "trade", "tone": "warn", "text": f"Buy {need} {item} here" + (f" @ {_cr(t['buy'])}" if t.get("buy") else "")})
        out.append(bar(f"{held}/{units} t loaded" if units else f"{held} t loaded", frac, "good" if full else "warn"))
    elif ts["at_to"]:
        if held:
            gain = f" · ≈ {_cr(held * int(t['sell']))}" if t.get("sell") else ""
            out.append({"kind": "trade", "tone": "good", "text": f"Sell {held} {item} here" + (f" @ {_cr(t['sell'])}" if t.get("sell") else "") + gain})
            out.append(bar(f"{held}/{units} t to sell" if units else f"{held} t to sell", frac, "good"))
        else:
            out.append({"kind": "trade", "tone": "good", "text": "Nothing left to sell here: trip done"})
    else:
        out.append({"kind": "trade", "tone": "info", "text": f"To: {t.get('to_station')} · {t.get('to_system')}"})
        if held < units or not held:
            out.append({"kind": "trade", "tone": "info", "text": f"From: {t.get('from_station')} · {t.get('from_system')}"})
        out.append(bar(f"{held}/{units} t in hold" if units else f"{held} t in hold", frac, "good" if full else "info"))
    return out


def cargo_lines(cargo: dict) -> list[dict]:
    count, cap = cargo.get("count") or 0, cargo.get("capacity") or 0
    out = [bar(f"Cargo {count}/{cap} t" if cap else f"Cargo {count} t", (count / cap) if cap else 0.0,
               "warn" if cap and count >= cap else "info")]
    for i in (cargo.get("items") or [])[:6]:
        out.append({"kind": "giver", "tone": "good" if i.get("mission") else "info", "text": f"   {i['name']}  {i['count']} t",
                    "cols": [i["name"] + (" (mission)" if i.get("mission") else ""), f"{i['count']} t"]})
    if len(cargo.get("items") or []) > 6:
        out.append({"kind": "giver", "tone": "info", "text": f"   +{len(cargo['items']) - 6} more"})
    if not cargo.get("items"):
        out.append({"kind": "giver", "tone": "info", "text": "   Empty"})
    return out


def cargomission_lines(ms: list[dict]) -> list[dict]:
    out = []
    for m in ms[:5]:
        total = m["total"] or 1
        out.append(bar(f"{m['commodity']} {m['done']}/{m['total']} t", m["done"] / total, "good" if m["ready"] else "warn"))
        where = " · ".join(x for x in (m.get("station"), m.get("system")) if x)
        extra = f"in hold {m['in_hold']}" + (f" · picked up {m['collected']}" if m["depot"] and m["collected"] else "")
        out.append({"kind": "giver", "tone": "info", "text": "   " + (f"→ {where} · " if where else "") + extra})
    if len(ms) > 5:
        out.append({"kind": "giver", "tone": "info", "text": f"   +{len(ms) - 5} more"})
    return out


def _short(n) -> str:
    n = int(n)
    if abs(n) >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if abs(n) >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


def giver_line(g: dict, st: dict) -> dict:
    """One mission giver in a stack. One kill counts for every giver at once, so kills needed = the biggest giver's need.
    The biggest carries the arrow; the others show how far under it they are ('-N' = N more kills' worth of missions fit
    without a single extra kill). Before any kills only the needed count is shown; once a stack is under way, done/needed."""
    need = max((x["needed"] for x in st["givers"]), default=0)
    started = any(x["done"] for x in st["givers"])
    done, needed = min(g["done"], g["needed"]), g["needed"]
    count = f"{done}/{needed}" if started else f"{needed}"
    if needed and done >= needed:
        note, tone = " ✓", "good"
    elif needed == need:
        note, tone = " ◀", "info"
    else:
        note, tone = f"  -{need - needed}", "warn"
    return {"kind": "giver", "tone": tone, "text": f"   {g['faction']}  {count}{note}",
            "cols": [g["faction"], count, note.strip()]}


def _rate(session, show) -> str:
    """' · ≈3.4M/hr' for the end of a popup, when you asked for it and there is something to estimate."""
    if not show.get("rate") or not session:
        return ""
    per_hour = session.get("potential_per_hour") or session.get("per_hour")
    return f" · ≈ {_short(per_hour)}/hr" if per_hour else ""


def _samples(show) -> dict:
    """What each widget looks like with made-up data: for the sample and for placing things while you move the overlay."""
    r = " · ≈ 3.4M/hr" if show.get("rate", True) else ""
    return {
        "pad": [{"kind": "pad", "tone": "info", "text": "Pad 23"}],
        "scan": [{"kind": "bounty", "tone": "warn", "text": "Jane Example · Anaconda"},
                 {"kind": "bounty", "tone": "warn", "text": "Bounty 120,000 cr · Example Faction" + r}],
        "kill": [{"kind": "kill", "tone": "good", "text": "Killed Jane Example · Anaconda"},
                 {"kind": "kill", "tone": "good", "text": "Bounty 120,000 cr acquired · pending" + r}],
        "missionkill": [{"kind": "massacre", "tone": "good", "text": "Mission kill · Example Pirates"},
                        {"kind": "giver", "tone": "info", "text": "   Ellis Union #3  9/15  6 to go", "cols": ["Ellis Union #3", "9/15", "6 to go"]}],
        "session": [{"kind": "session", "tone": "info", "text": "Pending 1,245,000 cr · 14 kills"}],
        "rate": [{"kind": "estimate", "tone": "info", "text": "≈ 3.4M/hr if handed in (1.1M banked)"}],
        "missions": [{"kind": "mission", "tone": "info", "text": "Missions 62% · 56/90 kills · 34 to go · ≈ 4.3M of 7.0M · 2 ready (1.8M)"}],
        "massacre": [{"kind": "massacre", "tone": "warn", "text": "Massacre · Example Pirates"},
                     {"kind": "massacre", "tone": "warn", "text": "62/90 kills · 28 to go · 7.0M · 12/20 missions"},
                     {"kind": "massacre", "tone": "info", "text": "Ratio 1.78 · 160 mission kills · 78K/kill"},
                     {"kind": "giver", "tone": "info", "text": "   Ellis Union  40/90 ◀"},
                     {"kind": "giver", "tone": "warn", "text": "   Dobrovolskiy Corp  22/70  -20"}],
        "trade": trade_lines({"track": {"commodity": "Gold", "from_station": "Example Port", "from_system": "Sol", "to_station": "Example Hub",
                                         "to_system": "Alpha Centauri", "units": 256, "buy": 9400, "sell": 10100}, "held": 180, "units": 256,
                              "at_from": False, "at_to": False}),
        "cargo": cargo_lines({"count": 180, "capacity": 256, "items": [{"name": "Gold", "count": 180}, {"name": "Food Cartridges", "count": 0, "mission": True}][:1]}),
        "cargomission": cargomission_lines([{"commodity": "Steel", "total": 1200, "done": 480, "ready": False, "depot": True, "collected": 600, "in_hold": 120,
                                              "station": "Example Port", "system": "Sol"}]),
    }


def build_lines(dock, target, kill, session, show, now, preview=False, moving=False, always=False, mission=None, spread=None, credit=None,
                recent=False, ttl=None, trade=None, cargo=None, cmissions=None) -> list[dict]:
    """Everything to draw, as one list. Every line says which widget it belongs to ("w"), so the window can place them apart."""
    if preview:
        return [dict(l, w=k) for k, ls in _samples(show).items() for l in ls]
    ttl = {**SECS, **(ttl or {})}
    lines: list[dict] = []
    mark = [0]

    def tag(widget: str) -> None:
        for l in lines[mark[0]:]:
            l["w"] = widget
        mark[0] = len(lines)

    if show.get("pad") and dock and dock.get("pad") is not None and not padshapes.for_station(dock.get("station_type"), dock["pad"]):
        lines.append({"kind": "pad", "tone": "info", "text": f"Pad {dock['pad']}"})      # outposts etc.: no diagram, so say the number
    tag("pad")
    if show.get("bounty") and target and now - target["at"] < ttl["scan"] and target.get("bounty", 0) > 0:
        who = " · ".join(x for x in (target.get("name"), target.get("ship")) if x)
        if who:
            lines.append({"kind": "bounty", "tone": "warn", "text": who})
        lines.append({"kind": "bounty", "tone": "warn",
                      "text": f"Bounty {_cr(target['bounty'])}" + (f" · {target['faction']}" if target.get("faction") else "") + _rate(session, show)})
    tag("scan")
    if show.get("kill") and kill and now - kill["at"] < ttl["kill"]:
        sc = kill.get("scanned")
        if sc:                              # the pilot you scanned: name them, and the bounty is yours (until handed in)
            lines.append({"kind": "kill", "tone": "good", "text": "Killed " + " · ".join(x for x in (sc.get("name"), sc.get("ship")) if x)})
            lines.append({"kind": "kill", "tone": "good", "text": f"Bounty {_cr(kill['reward'])} acquired · pending" + _rate(session, show)})
        else:
            lines.append({"kind": "kill", "tone": "good",
                          "text": f"+{_cr(kill['reward'])}" + (f" · {kill['victim']}" if kill.get("victim") else "") + " · pending" + _rate(session, show)})
    tag("kill")
    if show.get("missionkill") and credit and credit.get("missions"):
        lines.append({"kind": "massacre", "tone": "good", "text": f"Mission kill · {credit.get('target') or ''}".rstrip(" ·")})
        for m in credit["missions"][:6]:
            left = max(0, m["need"] - m["done"])
            name = f"{m['giver']} #{m['n']}" + (f"/{m['of']}" if m["of"] > 1 else "")
            note = "✓ full" if m["full"] else (f"{left} to go" if m["need"] else "")
            lines.append({"kind": "giver", "tone": "good" if m["full"] else "info", "text": f"   {name}  {m['done']}/{m['need']}  {note}".rstrip(),
                          "cols": [name, f"{m['done']}/{m['need']}", note]})
        if lines[-1]["kind"] == "giver" and _rate(session, show):
            lines[-1]["text"] += _rate(session, show)
            lines[-1]["cols"] = lines[-1]["cols"][:2] + [lines[-1]["cols"][2] + _rate(session, show)]
    tag("missionkill")
    if show.get("session") and session:
        pend = session.get("pending") or {}
        lost = session.get("died_vouchers", pend.get("vouchers"))        # (what was in the hold when you died is gone from "pending" by now)
        if session.get("died_now") and lost:
            lines.append({"kind": "died", "tone": "warn", "text": f"Died with {_cr(lost)} not handed in"})
        if session.get("kills") or pend.get("vouchers"):
            lines.append({"kind": "session", "tone": "info",
                          "text": (f"Pending {_cr(pend['vouchers'])} · {session.get('kills', 0)} kills" if pend.get("vouchers")
                                   else f"{session.get('kills', 0)} kills · nothing pending")})
    tag("session")
    if session and session.get("potential_per_hour") and (show.get("rate_always") or (show.get("rate_popup") and recent)):
        lines.append({"kind": "estimate", "tone": "info",
                      "text": f"≈ {_short(session['potential_per_hour'])}/hr if handed in ({_short(session.get('per_hour', 0))} banked)"})
    tag("rate")
    if show.get("mission") and mission:
        text = f"Missions {mission['percent']}% · ≈ {_short(mission['done_value'])} of {_short(mission['total_value'])}" if mission["open"] else "Missions"
        if mission["open"] and mission.get("kills_total"):         # how many kills that is: done/total and what is left (one stack), or the sum over several targets
            if mission.get("targets", 1) > 1:
                kills = f"{mission['kills_left']} kills to go across {mission['targets']} targets" if mission["kills_left"] else "all kills done"
            else:
                kills = f"{mission['kills_done']}/{mission['kills_total']} kills · {mission['kills_left']} to go" if mission["kills_left"] else f"all {mission['kills_total']} kills done"
            text = f"Missions {mission['percent']}% · {kills} · ≈ {_short(mission['done_value'])} of {_short(mission['total_value'])}"
        if mission["ready"]:
            text += f" · {mission['ready']} ready ({_short(mission['ready_value'])})"
        lines.append({"kind": "mission", "tone": "info", "text": text})
    tag("missions")
    if show.get("massacre") and spread:
        for st in spread[:3]:
            done = max(0, st["total"] - st["remaining"])
            lines.append({"kind": "massacre", "tone": "warn" if st["remaining"] else "good", "text": f"Massacre · {st['target']}"})
            more = (f"{done}/{st['total']} kills" if done else f"{st['total']} kills") + (f" · {st['remaining']} to go" if st["remaining"] and done else "") + ("" if st["remaining"] else " · done")
            more += f" · {_short(st['reward'])}" + (f" · {st['ready']} ready" if st["ready"] else "")
            if st.get("open_missions"):
                more += f" · {st['open_missions']}/{MISSION_CAP} missions"
            lines.append({"kind": "massacre", "tone": "warn" if st["remaining"] else "good", "text": more})
            if st.get("ratio"):
                lines.append({"kind": "massacre", "tone": "info",
                              "text": f"Ratio {st['ratio']:.2f} · {st.get('sum_kills', 0)} mission kills · {_short(st.get('reward_per_kill', 0))}/kill"})
            for g in sorted(st["givers"], key=lambda x: -x["needed"])[:MAX_GIVERS]:
                lines.append(giver_line(g, st))
            if st.get("usual"):
                lines.append({"kind": "giver", "tone": "warn", "text": "   Also look for: " + ", ".join(st["usual"])})
            if len(st["givers"]) > MAX_GIVERS:
                lines.append({"kind": "giver", "tone": "info", "text": f"   +{len(st['givers']) - MAX_GIVERS} more"})
    tag("massacre")
    if show.get("trade") and trade:
        lines.extend(trade_lines(trade))
    tag("trade")
    if show.get("cargo") and cargo:
        lines.extend(cargo_lines(cargo))
    tag("cargo")
    if show.get("cargomission") and cmissions:
        lines.extend(cargomission_lines(cmissions))
    tag("cargomission")
    if not lines and always and not moving:
        lines.append({"kind": "idle", "tone": "info", "text": "ED Slipstream overlay: waiting for docking, bounties and kills", "w": "hint"})
    if not lines and moving:
        lines.append({"kind": "move", "tone": "info", "text": "ED Slipstream overlay: drag me", "w": "hint"})
    return lines


def _last_events(conn, cmdr, event: str, n: int = 30) -> list[dict]:
    out = []
    try:
        for r in conn.execute("SELECT data FROM event_log WHERE cmdr=? AND event=? ORDER BY ts DESC, id DESC LIMIT ?", (cmdr, event, n)):
            try:
                out.append(json.loads(r["data"]))
            except (ValueError, TypeError):
                pass
    except Exception:
        pass
    return out


def build_examples(conn, cmdr, modes, show, now, dock=None):
    """Examples for placing things, drawn from your own latest journal entries where there are any (made-up ones otherwise).
    Every example panel starts with an EXAMPLE line, so it is never mistaken for live information."""
    made = _samples(show)
    real: dict[str, list] = {}
    when: dict[str, str] = {}
    own = lambda k: {x: (x == k) for x in ("pad", "bounty", "kill", "missionkill", "session", "mission", "massacre", "rate_always", "trade", "cargo", "cargomission")} | {"rate": show.get("rate", False)}
    if conn is not None and cmdr:
        try:
            scan = next((e for e in _last_events(conn, cmdr, "ShipTargeted") if (e.get("ScanStage") or 0) >= 3 and (e.get("Bounty") or 0) > 0), None)
            target = None
            if scan:
                target = {"cmdr": cmdr, "at": now - 1, "bounty": int(scan["Bounty"]), "faction": scan.get("Faction"),
                          "name": scan.get("PilotName_Localised") or scan.get("PilotName"), "ship": scan.get("Ship_Localised") or scan.get("Ship")}
                real["scan"] = build_lines(None, target, {}, None, own("bounty"), now - 1 + 1)
                when["scan"] = scan.get("timestamp", "")
            k = next((e for e in _last_events(conn, cmdr, "Bounty") if e.get("TotalReward") or e.get("Reward")), None)
            if k:
                kill = {"cmdr": cmdr, "at": now - 1, "reward": int(k.get("TotalReward") or k.get("Reward")),
                        "victim": k.get("VictimFaction_Localised") or k.get("VictimFaction")}
                if scan and (scan.get("Ship") or "").lower() == (k.get("Target") or "").lower() and scan.get("PilotName_Localised"):
                    kill["scanned"] = {"name": scan.get("PilotName_Localised"), "ship": scan.get("Ship_Localised") or scan.get("Ship")}
                real["kill"] = build_lines(None, {}, kill, None, own("kill"), now)
                when["kill"] = k.get("timestamp", "")
            cr_row, cr_ts = queries.state(conn, cmdr, "kill_credit")
            if cr_row and cr_row.get("missions"):
                real["missionkill"] = build_lines(None, {}, {}, None, own("missionkill"), now, credit=cr_row)
                when["missionkill"] = cr_ts or ""
            sess = queries.session_bounties(conn, cmdr)
            if sess and (sess.get("kills") or (sess.get("pending") or {}).get("vouchers")):
                real["session"] = build_lines(None, {}, {}, sess, own("session"), now)
                if sess.get("potential_per_hour"):
                    real["rate"] = build_lines(None, {}, {}, sess, own("rate_always"), now)
                when["session"] = when["rate"] = "this session"
            ms = queries.mission_summary(conn, cmdr)
            if ms:
                real["missions"] = build_lines(None, {}, {}, None, own("mission"), now, mission=ms)
                when["missions"] = "your open missions"
            sp = queries.massacre_spread(conn, cmdr)
            if sp:
                real["massacre"] = build_lines(None, {}, {}, None, own("massacre"), now, spread=sp)
                when["massacre"] = "your open stacks"
            cg = queries.cargo_now(conn, cmdr, False)
            tr = queries.trade_track(conn)
            if tr:
                real["trade"] = build_lines(None, {}, {}, None, own("trade"), now, trade=trade_state(tr, cg, None))
                when["trade"] = "your tracked trade"
            if cg.get("items"):
                real["cargo"] = build_lines(None, {}, {}, None, own("cargo"), now, cargo=cg)
                when["cargo"] = "your hold"
            cm = queries.cargo_missions(conn, cmdr, cg["items"])
            if cm:
                real["cargomission"] = build_lines(None, {}, {}, None, own("cargomission"), now, cmissions=cm)
                when["cargomission"] = "your cargo missions"
        except Exception:
            import logging
            logging.getLogger("edslipstream").exception("could not build overlay examples from the journal")
    out, notes = [], {}
    for k in WIDGETS:
        if modes.get(k, "off") == "off" or k == "pad":
            continue
        got = real.get(k)
        if got:
            tail = when.get(k, "")
            notes[k] = "EXAMPLE (your journal)"
        else:
            got = [dict(l) for l in made[k]]
            notes[k] = "EXAMPLE (made up)"
        out.append({"kind": "example", "tone": "accent", "text": f"{notes[k]}: {WIDGETS[k]['label']}", "w": k})
        out.extend(dict(l, w=k) for l in got)
    diagram = None
    if modes.get("pad", "off") != "off":
        d = dock
        if d is None and conn is not None and cmdr:
            row, _ = queries.state(conn, cmdr, "docking")
            d = row
        if d and d.get("pad") is not None:
            diagram = padshapes.for_station(d.get("station_type"), d["pad"], d.get("station") or "")
            notes["pad"] = "EXAMPLE (your last docking)"
        if diagram is None:
            diagram = padshapes.for_station("coriolis", 23, "")
            notes["pad"] = "EXAMPLE (made up)"
        out.insert(0, {"kind": "example", "tone": "accent", "text": f"{notes['pad']}: {WIDGETS['pad']['label']}", "w": "pad"})
    return out, diagram


def group_panels(lines: list[dict], diagram: dict | None, cfg: dict | None = None, phase: int | None = None, per: dict | None = None) -> list[dict]:
    """One panel per group that is switched on and has something to show: the lines of its items, in the order of its items. `per` (live):
    gid -> (lines, diagram) for that group; without it every group picks its items' lines out of `lines`. `phase` (examples only): a group
    then shows its items one after the other, and all together as the last step. Each panel carries where to put it and how big/see-through
    it is ("place"), and which setting a drag should update ("target", "key")."""
    out = []
    for gid, g in ((cfg or {}).get("groups") or {}).items():
        if not g.get("on", True):
            continue
        gl, gd = per[gid] if per is not None and gid in per else (lines, diagram)
        parts = [(it["w"], [l for l in gl if l.get("w") == it["w"]], gd if it["w"] == "pad" else None) for it in g["items"]]
        parts = [p for p in parts if p[1] or p[2]]
        if not parts:
            continue
        if phase is not None and len(parts) > 1 and phase % (len(parts) + 1) < len(parts):
            parts = [parts[phase % (len(parts) + 1)]]
        out.append({"id": "g:" + gid, "label": g["name"], "lines": [l for p in parts for l in p[1]],
                    "diagram": next((p[2] for p in parts if p[2]), None), "target": "groups", "key": gid,
                    "members": [p[0] for p in parts], "place": {x: g.get(x) for x in ("fx", "fy", "scale", "opacity")}})
    return out
