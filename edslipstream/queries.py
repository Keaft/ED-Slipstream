"""Read-only questions the web UI asks of the database."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import shipdata
from .features.commander import SHIP_NAMES, inventory_from
from .features.missions import is_pirate_target

SESSION_IDLE = timedelta(minutes=30)     # no events this long => session considered over
DOCKING_TTL = timedelta(minutes=10)


def parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def commanders(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT name, last_seen, credits, ship_type, ship_name, system FROM commanders ORDER BY last_seen DESC")]


def commander(conn, cmdr: str) -> dict | None:
    r = conn.execute("SELECT * FROM commanders WHERE name=?", (cmdr,)).fetchone()
    return dict(r) if r else None


def state(conn, cmdr: str, key: str):
    r = conn.execute("SELECT value, ts FROM state WHERE cmdr=? AND key=?", (cmdr, key)).fetchone()
    if not r:
        return None, None
    return json.loads(r["value"]), r["ts"]


# ------------------------------------------------------------------ pending (earned but not handed in)
def pending(conn, cmdr: str, since: str | None, now: datetime | None = None) -> dict:
    """What you have earned or are on the way to earning but not been paid yet.

    vouchers: bounties and combat bonds not yet handed in (`since` limits it to vouchers collected from then on).
    missions: reward of missions ready to hand in, plus the share of unfinished tracked massacre missions you have
    already killed for. With `since`, only missions accepted from then on count (so a rate per hour stays honest).
    The same figures without `since` describe everything outstanding.
    """
    q = "SELECT kind, COUNT(*) n, COALESCE(SUM(amount),0) total FROM vouchers WHERE cmdr=? AND redeemed_ts IS NULL AND lost_ts IS NULL"
    args: list = [cmdr]
    if since:
        q += " AND ts>=?"
        args.append(since)
    by_kind = {r["kind"]: (r["n"], r["total"]) for r in conn.execute(q + " GROUP BY kind", args)}
    ready = progress = 0
    ready_n = open_n = 0
    mq = "SELECT * FROM missions WHERE cmdr=? AND status IN ('active','redirected')"
    margs: list = [cmdr]
    if since:
        mq += " AND accepted_ts>=?"
        margs.append(since)
    for r in conn.execute(mq, margs):
        reward = r["reward"] or 0
        if r["status"] == "redirected":
            ready += reward
            ready_n += 1
        elif r["is_massacre"] and is_pirate_target(r["target_type"]) and r["kill_count"]:
            progress += int(reward * _progress(r) / r["kill_count"])
            open_n += 1
    out = {"bounty": by_kind.get("bounty", (0, 0))[1], "bond": by_kind.get("bond", (0, 0))[1],
           "kills": sum(n for n, _ in by_kind.values()),
           "missions_ready": ready, "missions_progress": progress, "missions_ready_n": ready_n, "missions_open_n": open_n}
    out["vouchers"] = out["bounty"] + out["bond"]
    out["missions"] = ready + progress
    out["total"] = out["vouchers"] + out["missions"]
    return out


# ------------------------------------------------------------------ income
RECENT_DAYS = 7


def rate_scope(conn) -> str:
    """What the per-hour figures average over: "recent" (all play in the last RECENT_DAYS days, a running average) or "session"."""
    r = conn.execute("SELECT value FROM meta WHERE key='rate_scope'").fetchone()
    return "session" if r and r["value"] == "session" else "recent"


def recent_rate(conn, cmdr: str, now: datetime) -> dict | None:
    """Earnings per hour of play over every session of the last RECENT_DAYS days. Only time played counts: the game being down
    after a crash and stretches away from the keyboard are left out of each session's hours."""
    since = fmt_ts(now - timedelta(days=RECENT_DAYS))
    hours, earned, n = 0.0, 0, 0
    for s in conn.execute("SELECT * FROM sessions WHERE cmdr=? AND COALESCE(last_ts, start_ts)>=? ORDER BY start_ts", (cmdr, since)).fetchall():
        start, last = parse_ts(s["start_ts"]), parse_ts(s["last_ts"])
        active = s["end_ts"] is None and last is not None and now - last < SESSION_IDLE
        end = now if active else (parse_ts(s["end_ts"]) or last)
        if not start or not end:
            continue
        h = max((end - start).total_seconds() - (s["gap_s"] or 0) - (s["idle_s"] or 0), 0) / 3600
        e = conn.execute("SELECT COALESCE(SUM(amount),0) FROM earnings WHERE cmdr=? AND ts>=? AND ts<=?",
                         (cmdr, s["start_ts"], fmt_ts(end))).fetchone()[0]
        hours, earned, n = hours + h, earned + e, n + 1
    if not n:
        return None
    hours = max(hours, 1 / 60)
    return {"days": RECENT_DAYS, "sessions": n, "play_hours": round(hours, 3), "earned": earned, "per_hour": int(earned / hours)}


def income(conn, cmdr: str, now: datetime | None = None) -> dict:
    now = now or utcnow()
    s = conn.execute("SELECT * FROM sessions WHERE cmdr=? ORDER BY start_ts DESC, id DESC LIMIT 1",
                     (cmdr,)).fetchone()
    out = {"session": None, "last_hour": 0, "last_hour_by_category": {}}
    if not s:
        return out
    start, last = parse_ts(s["start_ts"]), parse_ts(s["last_ts"])
    active = s["end_ts"] is None and last is not None and now - last < SESSION_IDLE
    end = now if active else (parse_ts(s["end_ts"]) or last)
    hours = max(((end - start).total_seconds() - (s["gap_s"] or 0)) / 3600, 1 / 60)      # time the game was down after a crash is not play time
    play = max(hours - (s["idle_s"] or 0) / 3600, 1 / 60)                                 # and neither are long silences (away from the keyboard)
    scope = rate_scope(conn)
    recent = recent_rate(conn, cmdr, now)
    rh = play if scope == "session" or not recent else recent["play_hours"]
    rows = conn.execute("""SELECT category, SUM(amount) AS total FROM earnings
                           WHERE cmdr=? AND ts>=? AND ts<=? GROUP BY category ORDER BY total DESC""",
                        (cmdr, s["start_ts"], fmt_ts(end))).fetchall()
    by_cat = {r["category"]: r["total"] for r in rows}
    total = sum(by_cat.values())
    out["session"] = {
        "start": s["start_ts"], "end": fmt_ts(end), "active": active,
        "hours": round(hours, 3), "play_hours": round(play, 3), "scope": scope, "earned": total,
        "per_hour": int((recent["earned"] if scope == "recent" and recent else total) / rh),
        "per_hour_session": int(total / play), "per_hour_clock": int(total / hours), "recent": recent,
        "by_category": by_cat,
    }
    pend = pending(conn, cmdr, s["start_ts"], now)
    out["session"]["pending"] = pend
    out["session"]["potential"] = total + pend["total"]
    base = recent["earned"] if scope == "recent" and recent else total
    out["session"]["potential_per_hour"] = int((base + pend["total"]) / rh)
    out["pending_all"] = pending(conn, cmdr, None, now)
    death, dts = state(conn, cmdr, "last_death")
    if death and dts and dts >= s["start_ts"]:
        out["session"]["died"] = dict(death, ts=dts)
    if active:
        hour_ago = fmt_ts(now - timedelta(hours=1))
        rows = conn.execute("""SELECT category, SUM(amount) AS total FROM earnings
                               WHERE cmdr=? AND ts>=? GROUP BY category ORDER BY total DESC""",
                            (cmdr, max(hour_ago, s["start_ts"]))).fetchall()
        out["last_hour_by_category"] = {r["category"]: r["total"] for r in rows}
        out["last_hour"] = sum(out["last_hour_by_category"].values())
    return out


# ------------------------------------------------------------------ missions
def _progress(r) -> int:
    if r["status"] == "redirected":
        return r["kill_count"] or 0
    p = (r["kills"] or 0) + (r["adjust"] or 0)
    return max(0, min(p, r["kill_count"] or p))


def mission_list(conn, cmdr: str, include_ended: bool = False) -> list[dict]:
    q = "SELECT * FROM missions WHERE cmdr=?"
    if not include_ended:
        q += " AND status IN ('active','redirected')"
    q += " ORDER BY accepted_ts DESC LIMIT 500"
    now = utcnow()
    out = []
    for r in conn.execute(q, (cmdr,)):
        d = dict(r)
        exp = parse_ts(r["expiry"])
        d["expired"] = bool(exp and exp < now and r["status"] == "active")
        tracked = r["is_massacre"] and is_pirate_target(r["target_type"]) and r["kill_count"] is not None
        d["progress"] = _progress(r) if tracked else None
        out.append(d)
    return out


def massacre(conn, cmdr: str) -> dict:
    """Group active massacre missions into stacks (one per target faction)."""
    rows = conn.execute("""SELECT * FROM missions WHERE cmdr=? AND is_massacre=1
                           AND status IN ('active','redirected')
                           ORDER BY accepted_ts, mission_id""", (cmdr,)).fetchall()
    now = utcnow()
    stacks: dict[str, dict] = {}
    for r in rows:
        target = r["target_faction"] or "Unknown target (accepted in a journal we don't have)"
        st = stacks.setdefault(target, {"target": target, "givers": {}, "reward": 0,
                                        "missions": 0, "systems": set(), "untracked": 0})
        g = st["givers"].setdefault(r["faction"] or "Unknown", {
            "faction": r["faction"] or "Unknown", "needed": 0, "done": 0, "reward": 0, "missions": []})
        prog = _progress(r)
        tracked = is_pirate_target(r["target_type"]) and r["kill_count"] is not None
        exp = parse_ts(r["expiry"])
        g["missions"].append({
            "mission_id": r["mission_id"], "kill_count": r["kill_count"], "progress": prog,
            "status": r["status"], "reward": r["reward"], "expiry": r["expiry"],
            "expired": bool(exp and exp < now and r["status"] == "active"),
            "target_type": r["target_type"], "tracked": tracked, "wing": bool(r["wing"]),
            "dest_system": r["dest_system"], "dest_station": r["dest_station"],
            "drift": r["redirect_drift"], "accepted": r["accepted_ts"],
        })
        if tracked:
            g["needed"] += r["kill_count"] or 0
            g["done"] += prog
        else:
            st["untracked"] += 1
        g["reward"] += r["reward"] or 0
        st["reward"] += r["reward"] or 0
        st["missions"] += 1
        if r["dest_system"]:
            st["systems"].add(r["dest_system"])

    result = []
    for st in stacks.values():
        givers = sorted(st["givers"].values(), key=lambda g: -(g["needed"] - g["done"]))
        for g in givers:
            g["remaining"] = g["needed"] - g["done"]
        remaining = max((g["remaining"] for g in givers), default=0)
        total_needed = max((g["needed"] for g in givers), default=0)
        sum_kills = sum(g["needed"] for g in givers)
        needs = sorted((g["needed"] for g in givers), reverse=True)
        for g in givers:       # difference to the biggest stack; the biggest shows its lead over the runner-up, negative
            g["delta"] = (needs[1] - needs[0]) if g["needed"] == needs[0] and len(needs) > 1 else g["needed"] - needs[0]
        result.append({
            "sum_kills": sum_kills,
            "ratio": round(sum_kills / total_needed, 2) if total_needed else 0,
            "reward_per_kill": round(st["reward"] / total_needed) if total_needed else 0,
            "target": st["target"], "reward": st["reward"], "missions": st["missions"],
            "systems": sorted(st["systems"]), "untracked": st["untracked"],
            "kills_remaining": remaining, "kills_total": total_needed,
            "limiting_giver": givers[0]["faction"] if givers and remaining else None,
            "ready": sum(1 for g in givers for m in g["missions"] if m["status"] == "redirected"),
            "givers": givers,
        })
    result.sort(key=lambda s: -s["reward"])
    # Historical accuracy of the estimate: how often were we exactly right at redirect?
    acc = conn.execute("""SELECT COUNT(*) AS n, SUM(CASE WHEN redirect_drift=0 THEN 1 ELSE 0 END) AS exact,
                          AVG(ABS(redirect_drift)) AS avg_off FROM missions
                          WHERE cmdr=? AND is_massacre=1 AND redirect_drift IS NOT NULL""", (cmdr,)).fetchone()
    recent_kills = conn.execute("SELECT ts, victim_faction, target, reward, system FROM kills WHERE cmdr=? "
                                "ORDER BY ts DESC LIMIT 15", (cmdr,)).fetchall()
    open_n = conn.execute("SELECT COUNT(*) FROM missions WHERE cmdr=? AND status IN ('active','redirected')", (cmdr,)).fetchone()[0]
    return {
        "open_missions": open_n,
        "stacks": result,
        "accuracy": {"checked": acc["n"] or 0, "exact": acc["exact"] or 0,
                     "avg_off": round(acc["avg_off"] or 0, 2)},
        "recent_kills": [dict(k) for k in recent_kills],
    }


# ------------------------------------------------------------------ ledger
STEP = 3600                      # the chart works in hourly steps
FLAG_EVENTS = {
    "ShipyardBuy": ("ship", "Bought"),
    "ShipyardSell": ("ship", "Sold"),
    "SellShipOnRebuy": ("ship", "Sold"),
    "Resurrect": ("rebuy", "Rebuy"),
    "CarrierBuy": ("carrier", "Fleet carrier bought"),
}


def _epoch(ts: str) -> int:
    dt = parse_ts(ts)
    return int(dt.timestamp()) if dt else 0


def ledger_series(conn, cmdr: str, is_current: bool, now: datetime | None = None) -> dict:
    """The whole history, resampled to hourly steps, as compact sparse lists.

    balance:  [[step, balance at the end of that hour], ...]  (carry forward between points)
    inflow / outflow: [[step, credits in / out during that hour], ...]
    flags:    [[step, kind, label], ...]  ship bought/sold, rebuys, carrier purchase
    """
    rows = conn.execute("""SELECT ts, event, category, amount, balance, note FROM ledger
                           WHERE cmdr=? ORDER BY ts, id""", (cmdr,)).fetchall()
    rows = [r for r in rows if r["ts"]]
    first = next((r for r in rows if r["balance"] is not None), None)
    if not first:
        return {"t0": None, "step": STEP, "n": 0, "balance": [], "inflow": [], "outflow": [], "flags": []}
    t0 = _epoch(first["ts"]) // STEP * STEP
    end = int((now or utcnow()).timestamp()) if is_current else _epoch(rows[-1]["ts"])
    n = max(2, (max(end, _epoch(rows[-1]["ts"])) - t0) // STEP + 1)
    bal: dict[int, int] = {}
    inflow: dict[int, int] = defaultdict(int)
    outflow: dict[int, int] = defaultdict(int)
    flags = []
    for r in rows:
        i = (_epoch(r["ts"]) - t0) // STEP
        if i < 0:
            continue
        if r["balance"] is not None:
            bal[i] = r["balance"]
        if r["amount"] > 0:
            inflow[i] += r["amount"]
        elif r["amount"] < 0:
            outflow[i] += -r["amount"]
        if r["event"] in FLAG_EVENTS and not (r["event"] == "ShipyardBuy" and r["amount"] > 0):
            kind, verb = FLAG_EVENTS[r["event"]]
            what = SHIP_NAMES.get((r["note"] or "").lower(), r["note"] or "")
            label = verb if kind != "ship" else f"{verb} {what}".strip()
            flags.append([i, kind, label])
    return {
        "t0": t0, "step": STEP, "n": int(n),
        "balance": sorted([i, b] for i, b in bal.items()),
        "inflow": sorted([i, v] for i, v in inflow.items()),
        "outflow": sorted([i, v] for i, v in outflow.items()),
        "flags": flags,
    }


STALE_DAYS = 14


def money_live(conn, cmdr: str, hours: float = 6, now: datetime | None = None) -> dict:
    """Balance over the last `hours` hours for the live graph, with an estimate line on top.

    points: [[epoch, balance, potential], ...]. `balance` is real money. `potential` is balance plus what is on the way: vouchers collected
    but not yet handed in at that moment (and, at the final point, unfinished missions). When a voucher is handed in, balance climbs up to
    where `potential` already was, so the estimate is filled in by the real thing.
    """
    now = now or utcnow()
    end = int(now.timestamp())
    start = end - int(hours * 3600)
    start_ts = fmt_ts(datetime.fromtimestamp(start, timezone.utc))
    rows = conn.execute("SELECT ts, balance FROM ledger WHERE cmdr=? AND balance IS NOT NULL AND ts>=? ORDER BY ts, id", (cmdr, start_ts)).fetchall()
    before = conn.execute("SELECT balance FROM ledger WHERE cmdr=? AND balance IS NOT NULL AND ts<? ORDER BY ts DESC, id DESC LIMIT 1", (cmdr, start_ts)).fetchone()
    # a voucher stops waiting when it is handed in or lost with the ship. One still open after STALE_DAYS is assumed to be one the journal
    # never showed being cashed in: it is left out of the estimate (and reported as "stale") rather than inflating the graph for ever.
    stale_from = fmt_ts(now - timedelta(days=STALE_DAYS))
    vouchers, stale = [], 0
    for v in conn.execute("""SELECT ts, COALESCE(redeemed_ts, lost_ts) AS gone, amount FROM vouchers
                             WHERE cmdr=? AND (gone IS NULL OR gone>=?)""", (cmdr, start_ts)):
        if v["gone"] is None and v["ts"] < stale_from:
            stale += v["amount"]
            continue
        vouchers.append((_epoch(v["ts"]), _epoch(v["gone"]) if v["gone"] else None, v["amount"]))

    def waiting(t: int) -> int:
        return sum(a for c, r, a in vouchers if c <= t and (r is None or r > t))

    pend = pending(conn, cmdr, None, now)
    marks = ([(start, before["balance"])] if before else []) + [(_epoch(r["ts"]), r["balance"]) for r in rows]
    # a point just before each voucher is collected or handed in, so the estimate steps rather than slopes
    steps = sorted({t for c, r, _ in vouchers for t in (c, r) if t and start <= t <= end})
    pts, bal = [], None
    events = sorted([(t, b) for t, b in marks] + [(t, None) for t in steps], key=lambda e: e[0])
    for t, b in events:
        if b is not None:
            bal = b
        if bal is not None:
            pts.append([t, bal, bal + waiting(t)])
    if bal is not None:
        pts.append([end, bal, bal + waiting(end) + pend["missions"]])
    pending_now = waiting(end) + pend["missions"]
    return {"start": start, "end": end, "hours": hours, "points": pts, "stale": stale, "stale_days": STALE_DAYS,
            "balance": bal, "pending": pending_now, "potential": (bal or 0) + pending_now}


def ledger_window(conn, cmdr: str, start: str, end: str, limit: int = 500) -> dict:
    """Everything the cards and the table under the chart need, for the time range in view."""
    args = (cmdr, start, end)
    cats_in = conn.execute("""SELECT category, SUM(amount) t FROM ledger WHERE cmdr=? AND ts>=? AND ts<? AND amount>0
                              GROUP BY category ORDER BY t DESC""", args).fetchall()
    cats_out = conn.execute("""SELECT category, -SUM(amount) t FROM ledger WHERE cmdr=? AND ts>=? AND ts<? AND amount<0
                               GROUP BY category ORDER BY t DESC""", args).fetchall()
    earned = conn.execute("""SELECT category, SUM(amount) t FROM earnings WHERE cmdr=? AND ts>=? AND ts<?
                             GROUP BY category ORDER BY t DESC""", args).fetchall()
    count = conn.execute("SELECT COUNT(*) FROM ledger WHERE cmdr=? AND ts>=? AND ts<? AND amount!=0", args).fetchone()[0]
    entries = conn.execute("""SELECT ts, event, category, amount, balance, note FROM ledger
                              WHERE cmdr=? AND ts>=? AND ts<? AND amount!=0 ORDER BY ts DESC, id DESC LIMIT ?""",
                           (*args, limit)).fetchall()
    return {
        "start": start, "end": end,
        "income_by_category": {r["category"]: r["t"] for r in cats_in},
        "spend_by_category": {r["category"]: r["t"] for r in cats_out},
        "earned_by_category": {r["category"]: r["t"] for r in earned},
        "entries": [dict(r) for r in entries],
        "entry_count": count,
    }


# ------------------------------------------------------------------ combat
COMBAT_IN = ("Bounties", "Combat bonds", "Combat missions")        # money in that comes from fighting
COMBAT_OUT = ("Rearm", "Repairs", "Rebuy")                          # what fighting costs: ammo, repairs, rebuys
_COMBAT = COMBAT_IN + COMBAT_OUT
_Q = ",".join("?" * len(_COMBAT))


def combat_series(conn, cmdr: str, is_current: bool, now: datetime | None = None) -> dict:
    """Combat money as the same hourly series the credits chart draws: `balance` is the running net of
    combat income minus combat costs (it starts at 0 with your first combat transaction)."""
    rows = conn.execute(f"""SELECT ts, event, category, amount FROM ledger WHERE cmdr=? AND category IN ({_Q}) AND amount!=0
                            ORDER BY ts, id""", (cmdr, *_COMBAT)).fetchall()
    if not rows:
        return {"t0": None, "step": STEP, "n": 0, "balance": [], "inflow": [], "outflow": [], "flags": []}
    t0 = _epoch(rows[0]["ts"]) // STEP * STEP
    end = int((now or utcnow()).timestamp()) if is_current else _epoch(rows[-1]["ts"])
    n = max(2, (max(end, _epoch(rows[-1]["ts"])) - t0) // STEP + 1)
    bal: dict[int, int] = {}
    inflow: dict[int, int] = defaultdict(int)
    outflow: dict[int, int] = defaultdict(int)
    flags, net = [], 0
    for r in rows:
        i = (_epoch(r["ts"]) - t0) // STEP
        net += r["amount"]
        bal[i] = net
        (inflow if r["amount"] > 0 else outflow)[i] += abs(r["amount"])
        if r["event"] == "Resurrect":
            flags.append([i, "rebuy", "Rebuy"])
    return {"t0": t0, "step": STEP, "n": int(n), "balance": sorted([i, b] for i, b in bal.items()),
            "inflow": sorted([i, v] for i, v in inflow.items()), "outflow": sorted([i, v] for i, v in outflow.items()), "flags": flags}


def combat_window(conn, cmdr: str, start: str, end: str, limit: int = 300) -> dict:
    """Everything the combat cards and tables need for the time range in view."""
    a = (cmdr, start, end)
    kills = {r["kind"]: (r["n"], r["total"]) for r in conn.execute(
        "SELECT kind, COUNT(*) n, COALESCE(SUM(reward),0) total FROM kills WHERE cmdr=? AND ts>=? AND ts<? GROUP BY kind", a)}
    top = lambda col, lim=8: [dict(r) for r in conn.execute(
        f"""SELECT COALESCE({col}, 'Unknown') name, COUNT(*) kills, COALESCE(SUM(reward),0) value FROM kills
            WHERE cmdr=? AND ts>=? AND ts<? GROUP BY name ORDER BY kills DESC, value DESC LIMIT {lim}""", a)]
    cin = {r["category"]: r["t"] for r in conn.execute(
        f"SELECT category, SUM(amount) t FROM ledger WHERE cmdr=? AND ts>=? AND ts<? AND amount>0 AND category IN ({_Q}) GROUP BY category", (*a, *_COMBAT))}
    cout = {r["category"]: r["t"] for r in conn.execute(
        f"SELECT category, -SUM(amount) t FROM ledger WHERE cmdr=? AND ts>=? AND ts<? AND amount<0 AND category IN ({_Q}) GROUP BY category", (*a, *_COMBAT))}
    count = conn.execute(f"SELECT COUNT(*) FROM ledger WHERE cmdr=? AND ts>=? AND ts<? AND amount!=0 AND category IN ({_Q})", (*a, *_COMBAT)).fetchone()[0]
    entries = conn.execute(f"""SELECT ts, event, category, amount, balance, note FROM ledger WHERE cmdr=? AND ts>=? AND ts<? AND amount!=0
                               AND category IN ({_Q}) ORDER BY ts DESC, id DESC LIMIT ?""", (*a, *_COMBAT, limit)).fetchall()
    recent = [dict(r) for r in conn.execute(
        "SELECT ts, kind, victim_faction, target, reward, system FROM kills WHERE cmdr=? AND ts>=? AND ts<? ORDER BY ts DESC, id DESC LIMIT 25", a)]
    n_kills = sum(v[0] for v in kills.values())
    income, costs = sum(cin.values()), sum(cout.values())
    return {"start": start, "end": end,
            "kills": {"total": n_kills, "bounty": kills.get("bounty", (0, 0)), "bond": kills.get("bond", (0, 0))},
            "by_type": top("target"), "by_faction": top("victim_faction"), "by_system": top("system"),
            "income_by_category": cin, "cost_by_category": cout, "income": income, "costs": costs, "net": income - costs,
            "cost_per_kill": round(costs / n_kills) if n_kills else None,
            "pending": pending(conn, cmdr, None),
            "entries": [dict(r) for r in entries], "entry_count": count, "recent": recent}


# ------------------------------------------------------------------ live
def live(conn, cmdr: str | None, livefiles, progress, is_current: bool) -> dict:
    out: dict = {
        "cmdr": cmdr,
        "is_current": is_current,
        "commanders": commanders(conn),
        "ingest": {"importing": progress.importing, "done": progress.done_files,
                   "total": progress.total_files, "last_event": progress.last_event_ts},
        "version": progress.version,
    }
    if not cmdr:
        return out
    c = commander(conn, cmdr) or {}
    status = livefiles.status_summary() if is_current else {}
    out["commander"] = c
    out["status"] = status
    out["balance"] = status.get("balance") if status.get("balance") is not None else c.get("credits")

    out["cargo"] = cargo_now(conn, cmdr, is_current, livefiles)

    dock, dock_ts = state(conn, cmdr, "docking")
    t = parse_ts(dock_ts)
    if dock and t and utcnow() - t < DOCKING_TTL:
        out["docking"] = dict(dock, ts=dock_ts)
    else:
        out["docking"] = None

    out["income"] = income(conn, cmdr)
    out["locker"] = ship_locker(livefiles) if is_current else {}
    m = massacre(conn, cmdr)
    out["massacre"] = {"stacks": [{k: s[k] for k in ("target", "kills_remaining", "kills_total", "reward",
                                                      "missions", "ready", "limiting_giver")}
                                  for s in m["stacks"]]}
    out["mission_count"] = conn.execute(
        "SELECT COUNT(*) FROM missions WHERE cmdr=? AND status IN ('active','redirected')", (cmdr,)).fetchone()[0]
    return out


def cargo_now(conn, cmdr: str, is_current: bool, livefiles=None) -> dict:
    """What is in the hold: the live Cargo.json for the current commander, else the last the journal said."""
    c = commander(conn, cmdr) or {}
    items, ts = state(conn, cmdr, "cargo")
    if is_current and livefiles:
        cj = livefiles.get("Cargo.json")
        if cj and cj.get("Vessel", "Ship") == "Ship" and "Inventory" in cj:
            items, ts = inventory_from(cj), cj.get("timestamp")
    items = items or []
    return {"items": items, "count": sum(i["count"] for i in items), "capacity": c.get("cargo_capacity"), "ts": ts}


def trade_track(conn) -> dict | None:
    """The trade picked in the Trade tab (one at a time), or None."""
    r = conn.execute("SELECT value FROM meta WHERE key='trade_track'").fetchone()
    try:
        return json.loads(r["value"]) if r and r["value"] else None
    except (ValueError, TypeError):
        return None


def cargo_missions(conn, cmdr: str, held: list | None = None) -> list[dict]:
    """Open cargo missions with how far along each is. Hauling jobs the game counts (CargoDepot) show what has been handed in;
    ordinary deliveries show what is in the hold, as a share of what the mission wants."""
    held = held or []
    out = []
    for r in conn.execute("SELECT * FROM missions WHERE cmdr=? AND status IN ('active','redirected') AND commodity IS NOT NULL "
                          "AND cargo_count>0 ORDER BY accepted_ts", (cmdr,)):
        name = (r["commodity"] or "").lower()
        inhold = sum(i["count"] for i in held if i.get("mission") and (i["name"] or "").lower() == name)
        total = r["cargo_count"]
        done = r["cargo_delivered"] if r["cargo_depot"] else min(inhold, total)
        out.append({"id": r["mission_id"], "title": r["title"], "commodity": r["commodity"], "total": total, "done": done,
                    "depot": bool(r["cargo_depot"]), "collected": r["cargo_collected"], "delivered": r["cargo_delivered"],
                    "in_hold": inhold, "station": r["dest_station"], "system": r["dest_system"], "status": r["status"],
                    "ready": r["status"] == "redirected" or done >= total})
    return out


# ------------------------------------------------------------------ ships
def _loadout(row) -> dict | None:
    if not row["loadout"]:
        return None
    try:
        return json.loads(row["loadout"])
    except ValueError:
        return None


def fleet(conn, cmdr: str) -> dict:
    """Every ship you own. The one you're flying first, then the rest by value."""
    c = commander(conn, cmdr) or {}
    active = c.get("ship_id")
    ships = []
    for r in conn.execute("SELECT * FROM ships WHERE cmdr=? AND sold=0", (cmdr,)):
        lo = _loadout(r)
        is_active = r["ship_id"] == active
        if is_active:
            where = {"system": c.get("system"), "station": c.get("station") if c.get("docked") else None}
        else:
            where = {"system": r["system"], "station": r["station"]}
        mods = [m for m in (lo or {}).get("Modules", []) if shipdata.slot_group(m.get("Slot") or "")]
        ships.append({
            "ship_id": r["ship_id"], "type": r["ship_type"], "name": r["ship_name"], "ident": r["ship_ident"],
            "active": is_active, "value": r["value"], "in_transit": bool(r["in_transit"]), **where,
            "has_loadout": lo is not None, "loadout_ts": r["ts"],
            "jump_range": round(lo["MaxJumpRange"], 2) if lo and lo.get("MaxJumpRange") else None,
            "cargo": lo.get("CargoCapacity") if lo else None,
            "unladen_mass": lo.get("UnladenMass") if lo else None,
            "fuel_main": (lo.get("FuelCapacity") or {}).get("Main") if lo else None,
            "pad": shipdata.pad_size(lo.get("Ship")) if lo else None,
            "rebuy": lo.get("Rebuy") if lo else None,
            "engineered": sum(1 for m in mods if m.get("Engineering")),
            "modules": len(mods),
        })
    ships.sort(key=lambda s: (not s["active"], -(s["value"] or 0), s["ship_id"]))
    return {"ships": ships, "active_id": active, "total_value": sum(s["value"] or 0 for s in ships),
            "no_loadout": sum(1 for s in ships if not s["has_loadout"])}


def ship_detail(conn, cmdr: str, ship_id: int, power: dict | None = None) -> dict | None:
    r = conn.execute("SELECT * FROM ships WHERE cmdr=? AND ship_id=? AND sold=0", (cmdr, ship_id)).fetchone()
    if not r:
        return None
    lo = _loadout(r)
    out = {"ship_id": r["ship_id"], "type": r["ship_type"], "name": r["ship_name"], "ident": r["ship_ident"],
           "value": r["value"], "has_loadout": lo is not None, "loadout_ts": r["ts"], "modules": None, "stats": None}
    if lo:
        fuel = lo.get("FuelCapacity") or {}
        out["stats"] = {
            "jump_range": lo.get("MaxJumpRange"), "cargo": lo.get("CargoCapacity"),
            "fuel_main": fuel.get("Main"), "fuel_reserve": fuel.get("Reserve"), "unladen_mass": lo.get("UnladenMass"),
            "hull_value": lo.get("HullValue"), "modules_value": lo.get("ModulesValue"), "rebuy": lo.get("Rebuy"),
            "hull_health": lo.get("HullHealth"), "hot": bool(lo.get("Hot")),
        }
        out["modules"] = shipdata.modules(lo)
        if power:
            out["power"] = apply_power(out["modules"], power)
    return out


def apply_power(groups: dict, info: dict) -> dict | None:
    """ModulesInfo.json lists the flown ship's modules with their power draw and priority group.
    It only describes the ship you are in right now, so the caller passes it for that ship alone."""
    by_slot = {m.get("Slot"): m for m in info.get("Modules") or [] if isinstance(m, dict)}
    total = 0.0
    seen = 0
    for rows in groups.values():
        for e in rows:
            m = by_slot.get(e["slot"])
            if not m or m.get("Power") is None:
                continue
            e["power"] = round(float(m["Power"]), 2)
            if m.get("Priority") is not None:
                e["power_group"] = int(m["Priority"]) + 1      # the game shows groups 1-5, the file counts from 0
            total += float(m["Power"])
            seen += 1
    return {"draw": round(total, 2), "modules": seen, "ts": info.get("timestamp")} if seen else None


# ------------------------------------------------------------------ fleet carrier
def carrier_pick(conn, cmdr: str, carrier_id: int | None = None):
    rows = conn.execute("SELECT * FROM carrier WHERE cmdr=? ORDER BY ts DESC", (cmdr,)).fetchall()
    if carrier_id is not None:
        for r in rows:
            if r["carrier_id"] == carrier_id:
                return r, rows
    # the one with the freshest readings; ones with no name were only ever seen in passing
    best = next((r for r in rows if r["name"]), rows[0] if rows else None)
    return best, rows


def carrier_ids(conn, cmdr: str, cur) -> list[int]:
    """Journals have carried the same callsign under several CarrierIDs over the years
    (yours shows three), so everything with that callsign is treated as one carrier."""
    if cur["callsign"]:
        return [r[0] for r in conn.execute("SELECT carrier_id FROM carrier WHERE cmdr=? AND callsign=?",
                                           (cmdr, cur["callsign"]))]
    return [cur["carrier_id"]]


def _in(ids) -> str:
    return ",".join(str(int(i)) for i in ids)


def carrier_info(conn, cmdr: str, carrier_id: int | None = None) -> dict:
    cur, rows = carrier_pick(conn, cmdr, carrier_id)
    if not cur:
        return {"carrier": None, "carriers": []}
    c = dict(cur)
    c["taxes"] = json.loads(c["taxes"]) if c.get("taxes") else {}
    c["crew"] = json.loads(c["crew"]) if c.get("crew") else []
    ids = carrier_ids(conn, cmdr, cur)
    orders = conn.execute(f"SELECT commodity, kind, qty, price, black, ts FROM carrier_orders WHERE cmdr=? AND carrier_id = {int(cur["carrier_id"])} "
                          "ORDER BY kind, commodity", (cmdr,)).fetchall()
    c["orders"] = [dict(o) for o in orders]
    seen, carriers = set(), []
    for r in rows:
        key = r["callsign"] or r["carrier_id"]
        if key not in seen:
            seen.add(key)
            carriers.append({"carrier_id": r["carrier_id"], "name": r["name"], "callsign": r["callsign"]})
    cap = conn.execute("SELECT ts, summary FROM carrier_capi WHERE cmdr=? AND (callsign=? OR callsign IS NULL) ORDER BY id DESC LIMIT 1",
                       (cmdr, c.get("callsign"))).fetchone()
    frontier = None
    if cap:
        try:
            frontier = dict(json.loads(cap["summary"]), ts=cap["ts"])
        except ValueError:
            pass
    return {"carrier": c, "carriers": carriers, "frontier": frontier}


def carrier_series(conn, cmdr: str, is_current: bool, carrier_id: int | None = None, now: datetime | None = None) -> dict:
    """Same shape as ledger_series, built from the carrier's own ledger."""
    cur, _ = carrier_pick(conn, cmdr, carrier_id)
    empty = {"t0": None, "step": STEP, "n": 0, "balance": [], "inflow": [], "outflow": [], "flags": []}
    if not cur:
        return empty
    ids = carrier_ids(conn, cmdr, cur)
    rows = conn.execute(f"""SELECT ts, event, category, amount, balance, note FROM carrier_ledger
                           WHERE cmdr=? AND carrier_id IN ({_in(ids)}) ORDER BY ts, id""", (cmdr,)).fetchall()
    first = next((r for r in rows if r["balance"] is not None), None)
    if not first:
        return empty
    t0 = _epoch(first["ts"]) // STEP * STEP
    end = int((now or utcnow()).timestamp()) if is_current else _epoch(rows[-1]["ts"])
    n = max(2, (max(end, _epoch(rows[-1]["ts"])) - t0) // STEP + 1)
    bal: dict[int, int] = {}
    inflow: dict[int, int] = defaultdict(int)
    outflow: dict[int, int] = defaultdict(int)
    flags = []
    for r in rows:
        i = (_epoch(r["ts"]) - t0) // STEP
        if i < 0:
            continue
        if r["balance"] is not None:
            bal[i] = r["balance"]
        if r["amount"] > 0:
            inflow[i] += r["amount"]
        elif r["amount"] < 0:
            outflow[i] += -r["amount"]
        if r["event"] == "CarrierJump":
            flags.append([i, "carrier", r["note"] or "Jump"])
    for r in conn.execute("SELECT ts, balance FROM carrier_capi WHERE cmdr=? AND balance IS NOT NULL AND (callsign=? OR callsign IS NULL) ORDER BY id",
                          (cmdr, cur["callsign"])):
        i = (_epoch(r["ts"]) - t0) // STEP
        if 0 <= i < n:
            bal[i] = r["balance"]              # Frontier's own figure wins for its hour
    return {"t0": t0, "step": STEP, "n": int(n), "balance": sorted([i, b] for i, b in bal.items()),
            "inflow": sorted([i, v] for i, v in inflow.items()),
            "outflow": sorted([i, v] for i, v in outflow.items()), "flags": flags}


def carrier_window(conn, cmdr: str, start: str, end: str, carrier_id: int | None = None, limit: int = 500) -> dict:
    cur, _ = carrier_pick(conn, cmdr, carrier_id)
    if not cur:
        return {"start": start, "end": end, "income_by_category": {}, "spend_by_category": {}, "entries": [], "entry_count": 0}
    ids = _in(carrier_ids(conn, cmdr, cur))
    args = (cmdr, start, end)
    cats_in = conn.execute(f"""SELECT category, SUM(amount) t FROM carrier_ledger WHERE cmdr=? AND carrier_id IN ({ids}) AND ts>=? AND ts<?
                              AND amount>0 GROUP BY category ORDER BY t DESC""", args).fetchall()
    cats_out = conn.execute(f"""SELECT category, -SUM(amount) t FROM carrier_ledger WHERE cmdr=? AND carrier_id IN ({ids}) AND ts>=? AND ts<?
                               AND amount<0 GROUP BY category ORDER BY t DESC""", args).fetchall()
    count = conn.execute(f"SELECT COUNT(*) FROM carrier_ledger WHERE cmdr=? AND carrier_id IN ({ids}) AND ts>=? AND ts<? AND "
                         "(amount!=0 OR event IN ('CarrierJump','CarrierCrewServices','CarrierBuy'))", args).fetchone()[0]
    entries = conn.execute(f"""SELECT ts, event, category, amount, balance, note FROM carrier_ledger
                              WHERE cmdr=? AND carrier_id IN ({ids}) AND ts>=? AND ts<? AND (amount!=0 OR event IN ('CarrierJump','CarrierCrewServices','CarrierBuy'))
                              ORDER BY ts DESC, id DESC LIMIT ?""", (*args, limit)).fetchall()
    ents = [dict(r) for r in entries]
    for r in conn.execute("SELECT ts, balance FROM carrier_capi WHERE cmdr=? AND ts>=? AND ts<? AND (callsign=? OR callsign IS NULL)",
                          (cmdr, start, end, cur["callsign"])):
        ents.append({"ts": r["ts"], "event": "FrontierReading", "category": "Frontier reading", "amount": 0,
                     "balance": r["balance"], "note": "Balance as reported by Frontier"})
        count += 1
    ents.sort(key=lambda x: x["ts"], reverse=True)
    return {"start": start, "end": end,
            "income_by_category": {r["category"]: r["t"] for r in cats_in},
            "spend_by_category": {r["category"]: r["t"] for r in cats_out},
            "entries": ents[:limit], "entry_count": count}


def carrier_calc_saved(conn) -> dict:
    r = conn.execute("SELECT value FROM meta WHERE key='carrier_calc'").fetchone()
    try:
        return json.loads(r[0]) if r else {}
    except ValueError:
        return {}


def carrier_actual_saved(conn) -> dict:
    """The carrier's real order prices, as last read from Frontier (see carriercalc.observe_actual)."""
    r = conn.execute("SELECT value FROM meta WHERE key='carrier_actual'").fetchone()
    try:
        return json.loads(r[0]) if r else {}
    except ValueError:
        return {}


# ------------------------------------------------------------------ station files
def carrier_station(carrier: dict | None, livefiles) -> dict | None:
    """What Shipyard.json / Outfitting.json last showed, if it was at this carrier (they are rewritten at any station)."""
    if not carrier or not carrier.get("callsign"):
        return None
    out = {}
    for name, key in (("Shipyard.json", "ships"), ("Outfitting.json", "modules")):
        d = livefiles.get(name)
        if d and str(d.get("StationName", "")).upper() == carrier["callsign"].upper():
            out["ts"] = max(out.get("ts") or "", d.get("timestamp") or "")
            out["system"] = d.get("StarSystem")
            if key == "ships":
                out["ships"] = [{"type": x.get("ShipType_Localised") or SHIP_NAMES.get(str(x.get("ShipType", "")).lower()) or shipdata._title(str(x.get("ShipType", ""))),
                                 "price": x.get("ShipPrice")} for x in d.get("PriceList") or [] if isinstance(x, dict)]
            else:
                out["modules"] = len(d.get("Items") or [])
    return out or None


def ship_locker(livefiles) -> dict:
    d = livefiles.get("ShipLocker.json")
    if not d:
        return {}
    rows = lambda k: [{"name": x.get("Name_Localised") or str(x.get("Name", "")).replace("_", " ").title(), "count": x.get("Count", 0)}
                      for x in d.get(k) or [] if isinstance(x, dict) and x.get("Count")]
    out = {"items": rows("Items"), "components": rows("Components"), "consumables": rows("Consumables"), "data": rows("Data")}
    out["total"] = sum(r["count"] for k in ("items", "components", "consumables", "data") for r in out[k])
    out["ts"] = d.get("timestamp")
    return out


def session_bounties(conn, cmdr: str) -> dict | None:
    """Kills, pending vouchers and the hourly estimate for the session you are playing now (None when none is running)."""
    r = conn.execute("SELECT start_ts, end_ts FROM sessions WHERE cmdr=? ORDER BY start_ts DESC LIMIT 1", (cmdr,)).fetchone()
    if not r or r["end_ts"]:
        return None
    k = conn.execute("SELECT COALESCE(SUM(reward),0), COUNT(*) FROM kills WHERE cmdr=? AND ts>=?", (cmdr, r["start_ts"])).fetchone()
    ses = income(conn, cmdr).get("session") or {}
    return {"total": k[0], "kills": k[1], "since": r["start_ts"],
            "pending": ses.get("pending") or pending(conn, cmdr, r["start_ts"]),
            "earned": ses.get("earned", 0), "per_hour": ses.get("per_hour", 0),
            "potential_per_hour": ses.get("potential_per_hour", 0), "died": ses.get("died")}


def stack_stations(conn, cmdr: str, days: int = 14) -> set[str]:
    """Stations you stack massacre missions at: where you took one in the last `days` days, or where open ones are handed in."""
    since = fmt_ts(utcnow() - timedelta(days=days))
    rows = conn.execute("""SELECT accepted_station AS st FROM missions WHERE cmdr=? AND is_massacre=1 AND accepted_ts>=? AND accepted_station IS NOT NULL
                           UNION SELECT dest_station FROM missions WHERE cmdr=? AND is_massacre=1 AND status IN ('active','redirected')
                           AND dest_station IS NOT NULL""", (cmdr, since, cmdr)).fetchall()
    return {r[0] for r in rows if r[0]}


def stack_factions(conn, cmdr: str, days: int = 30) -> set[str]:
    """Factions that gave you pirate massacre missions lately (or hold open ones): their stations offer the same kind."""
    since = fmt_ts(utcnow() - timedelta(days=days))
    out = set()
    for r in conn.execute("""SELECT faction, target_type, status, accepted_ts FROM missions WHERE cmdr=? AND is_massacre=1""", (cmdr,)):
        if r["faction"] and is_pirate_target(r["target_type"]) and (r["status"] in ("active", "redirected") or (r["accepted_ts"] or "") >= since):
            out.add(r["faction"])
    return out


def _usual_givers(conn, cmdr: str, target: str, have: set, days: int = 30) -> list[str]:
    """Factions that gave you pirate massacre missions against this target lately but have none open now: the ones to look for on
    the board. Missions between two warring factions (non-pirate targets) are ignored, so those never show up here."""
    since = fmt_ts(utcnow() - timedelta(days=days))
    counts: dict[str, int] = {}
    for r in conn.execute("""SELECT faction, target_type FROM missions WHERE cmdr=? AND is_massacre=1 AND target_faction=?
                             AND accepted_ts>=?""", (cmdr, target, since)):
        if r["faction"] and r["faction"] not in have and is_pirate_target(r["target_type"]):
            counts[r["faction"]] = counts.get(r["faction"], 0) + 1
    return [f for f, _ in sorted(counts.items(), key=lambda kv: -kv[1])][:4]


def massacre_spread(conn, cmdr: str) -> list[dict]:
    """The open massacre stacks as a short list for the overlay: per target, kills done/needed and each giver's share."""
    out = []
    open_n = conn.execute("SELECT COUNT(*) FROM missions WHERE cmdr=? AND status IN ('active','redirected')", (cmdr,)).fetchone()[0]
    for st in massacre(conn, cmdr)["stacks"]:
        if not st["kills_total"] and not st["ready"]:
            continue
        givers = [{"faction": g["faction"], "done": g["done"], "needed": g["needed"], "reward": g["reward"],
                   "missions": len(g["missions"]), "delta": g["delta"], "ready": sum(1 for m in g["missions"] if m["status"] == "redirected")}
                  for g in st["givers"]]
        usual = _usual_givers(conn, cmdr, st["target"], {g["faction"] for g in st["givers"]})
        out.append({"open_missions": open_n, "usual": usual, "target": st["target"], "total": st["kills_total"], "remaining": st["kills_remaining"],
                    "reward": st["reward"], "missions": st["missions"], "ready": st["ready"], "givers": givers,
                    "ratio": st["ratio"], "sum_kills": st["sum_kills"], "reward_per_kill": st["reward_per_kill"]})
    return out


def mission_summary(conn, cmdr: str) -> dict | None:
    """Where your open massacre missions stand: share done, the reward that share is worth, and what is ready to hand in."""
    done_value = total_value = ready_value = 0
    ready_n = open_n = 0
    for r in conn.execute("SELECT * FROM missions WHERE cmdr=? AND status IN ('active','redirected')", (cmdr,)):
        reward = r["reward"] or 0
        if r["status"] == "redirected":
            ready_value += reward
            ready_n += 1
        elif r["is_massacre"] and is_pirate_target(r["target_type"]) and r["kill_count"]:
            open_n += 1
            total_value += reward
            done_value += int(reward * _progress(r) / r["kill_count"])
    if not (open_n or ready_n):
        return None
    # Kills: each target faction is its own stack, and one kill counts for every giver in it, so a stack needs as many
    # kills as its biggest giver (the same figures as the massacre view).
    stacks = [st for st in massacre(conn, cmdr)["stacks"] if st["kills_total"]]
    kills_total = sum(st["kills_total"] for st in stacks)
    kills_left = sum(st["kills_remaining"] for st in stacks)
    return {"open": open_n, "ready": ready_n, "done_value": done_value, "total_value": total_value, "ready_value": ready_value,
            "percent": round(100 * done_value / total_value) if total_value else 0,
            "kills_total": kills_total, "kills_left": kills_left, "kills_done": kills_total - kills_left, "targets": len(stacks)}

# ------------------------------------------------------------------ colonisation
def colony(conn, cmdr: str, system: str | None) -> dict:
    """Construction depots you have visited, and the chosen system's build in detail."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM colony_depots WHERE cmdr=? ORDER BY ts DESC", (cmdr,))]
    systems = []
    for r in rows:
        if r["system"] and r["system"] not in systems:
            systems.append(r["system"])
    c = commander(conn, cmdr) or {}
    cap = c.get("cargo_capacity") or 0
    given = {r["market_id"]: r["t"] for r in conn.execute(
        "SELECT market_id, SUM(amount) t FROM colony_given WHERE cmdr=? GROUP BY market_id", (cmdr,))}
    depots = []
    for r in rows:
        if system and r["system"] != system:
            continue
        res = json.loads(r.pop("resources") or "[]")
        need = [dict(x, remaining=max(0, x["required"] - x["provided"])) for x in res]
        left = sum(x["remaining"] for x in need)
        depots.append({**r, "resources": sorted(need, key=lambda x: -x["remaining"]), "remaining": left,
                       "required": sum(x["required"] for x in res),
                       "cost_left": sum(x["remaining"] * (x.get("payment") or 0) for x in need),
                       "given": given.get(r["market_id"], 0), "trips": -(-left // cap) if cap and left else None})
    return {"system": system, "systems": systems, "depots": depots, "cargo": cap, "here": c.get("system")}
