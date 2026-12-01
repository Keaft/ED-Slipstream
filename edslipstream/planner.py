"""The colonisation planner: which nearby systems are worth building in, and why.

The rules come from the community guide to colonisation (a player-made reference; the game does not publish them):
ground slots from a body's size and features, economies from body type, what each activity wants from a system.
The scores are rules of thumb built on that guide, not the game's own numbers, and every score comes with its reasons.
What the data cannot tell us is said so: whether a system is already claimed, the number of orbital slots, and the
state of the local factions all have to be checked in the game's galaxy map or on Raven Colonial.
"""
from __future__ import annotations

import json
import math

GOALS = [("all", "Best all-round start"), ("mining", "Mining"), ("hauling", "Hauling and trade"),
         ("missions", "Missions (wing mining)"), ("bounty", "Bounty hunting and piracy"), ("population", "Big population")]
SOURCE_RANK = {"journal": 0, "edsm": 1, "eddn": 2}
GOOD_STARS = ("A", "F", "G", "K")            # the guide's best classes for agriculture and population


def klass(sub: str | None) -> str:
    s = (sub or "").lower()
    for key, k in (("earth", "elw"), ("water world", "ww"), ("high metal", "hmc"), ("metal-rich", "mr"), ("metal rich", "mr"),
                   ("rocky ice", "rockyice"), ("icy", "icy"), ("rocky", "rocky"), ("gas giant", "gas"), ("helium", "gas"),
                   ("water giant", "gas"), ("ammonia", "ammonia")):
        if key in s:
            return k
    return "other"


def star_letter(sub: str | None) -> str:
    """'K star' (journal) or 'K (Yellow-Orange) Star' (EDSM) -> 'K'; neutron stars 'N', black holes 'H'."""
    s = (sub or "").strip()
    low = s.lower()
    if "neutron" in low or low in ("n star", "n"):
        return "N"
    if "black hole" in low or low in ("h star", "h"):
        return "H"
    return s[:1].upper()


def ground_slots(b: dict) -> int | None:
    """The guide's rule: colder than 700 K and under 2.7 g, then size, atmosphere, terraformable, HMC and geology add up (max 7)."""
    if b.get("kind") != "planet" or klass(b.get("subtype")) in ("gas", "other", "ammonia"):
        return 0
    t, g, r = b.get("temp_k"), b.get("gravity_g"), b.get("radius_km")
    if (t is not None and t >= 700) or (g is not None and g >= 2.7):
        return 0
    if r is None:
        return None
    n = 1 if r < 1500 else 2 if r < 3750 else 3 if r < 6000 else 4
    n += 2 * bool(b.get("atmosphere")) + 1 * bool(b.get("terraformable")) + 1 * (klass(b.get("subtype")) == "hmc") + 1 * bool(b.get("geo"))
    return min(7, n)


def analyse(bodies: list[dict]) -> dict:
    stars = sorted((b for b in bodies if b["kind"] == "star"), key=lambda b: (b.get("dist_ls") or 0, b["body_id"]))
    planets = [b for b in bodies if b["kind"] == "planet"]
    a = {"known": len(bodies), "planets": len(planets), "star": star_letter(stars[0]["subtype"]) if stars else None,
         "exotic": sum(1 for s in stars if star_letter(s["subtype"]) in ("N", "H")), "slotted": [], "unknown_size": 0}
    a.update({k: 0 for k in ("elw", "ww", "hmc", "mr", "rocky", "icy", "rockyice", "gas", "ringed", "ring_reserve", "volcanic",
                             "bio", "geo", "terraformable", "slots")})
    a["ring_types"] = {}
    for p in planets:
        k = klass(p["subtype"])
        if k in a:
            a[k] += 1
        rings = json.loads(p["rings"]) if p.get("rings") else []
        if rings:
            a["ringed"] += 1
            for r in rings:
                a["ring_types"][r] = a["ring_types"].get(r, 0) + 1
            if (p.get("reserve") or "") in ("Pristine", "Major"):
                a["ring_reserve"] += 1
        a["volcanic"] += bool(p.get("volcanism"))
        a["bio"] += bool(p.get("bio"))
        a["geo"] += bool(p.get("geo"))
        a["terraformable"] += bool(p.get("terraformable"))
        n = ground_slots(p)
        if n is None:
            a["unknown_size"] += 1
        elif n:
            a["slots"] += n
            a["slotted"].append({"name": p.get("name"), "kind": k, "slots": n, "dist_ls": p.get("dist_ls"), "geo": bool(p.get("geo")),
                                 "volcanic": bool(p.get("volcanism")), "reserve": p.get("reserve")})
    return a


def _cap(x, hi):
    return min(x, hi)


def score_mining(a):
    pts, why = 0, []
    ext = [s for s in a["slotted"] if s["kind"] in ("hmc", "mr")]
    if ext:
        pts += _cap(12 * len(ext), 36)
        why.append(f"{len(ext)} metal-rich surface{'s' if len(ext) > 1 else ''} give pure extraction (the guide: a clean HMC or metal-rich body is the simplest mining economy)")
    metal = a["ring_types"].get("Metallic", 0) + a["ring_types"].get("Metal Rich", 0)
    icy = a["ring_types"].get("Icy", 0)
    if metal or icy:
        pts += _cap(8 * (metal + icy), 24)
        why.append(f"rings to mine: {metal} metallic or metal-rich (platinum, osmium), {icy} icy (low temperature diamonds)")
    if a["ring_reserve"]:
        pts += _cap(8 * a["ring_reserve"], 16)
        why.append(f"{a['ring_reserve']} ringed bod{'ies' if a['ring_reserve'] > 1 else 'y'} with pristine or major reserves")
    vol = sum(1 for s in a["slotted"] if s["volcanic"] and s["kind"] in ("hmc", "mr"))
    if vol:
        pts += _cap(6 * vol, 12)
        why.append("volcanism adds to extraction")
    if a["geo"]:
        pts += 6
        why.append("geological signals add to extraction")
    return min(100, pts), why


def score_hauling(a):
    pts, why = 0, []
    econ = {}
    for s in a["slotted"]:
        e = {"hmc": "extraction", "mr": "extraction", "rocky": "refinery", "icy": "industrial", "rockyice": "refinery",
             "elw": "agriculture", "ww": "agriculture"}.get(s["kind"])
        if e:
            econ[e] = econ.get(e, 0) + s["slots"]
    if econ:
        top, share = max(econ.items(), key=lambda kv: kv[1]), max(econ.values()) / sum(econ.values())
        pts += round(40 * share)
        why.append(f"mostly {top[0]} ({round(100 * share)}% of the usable surface): the guide says purity matters most for trade")
    if a["slots"] >= 3:
        pts += 20
        why.append(f"{a['slots']} ground slots, room for several stations to trade between")
    elif a["slots"] >= 1:
        pts += 8
    near = [s for s in a["slotted"] if s["dist_ls"] is not None and s["dist_ls"] < 1500]
    if near:
        pts += 15
        why.append("usable bodies close to the main star, so short supercruise legs")
    if a["star"] in GOOD_STARS:
        pts += 5
    return min(100, pts), why


def score_missions(a):
    ext = [s for s in a["slotted"] if s["kind"] in ("hmc", "mr")]
    other = [s for s in a["slotted"] if s["kind"] not in ("hmc", "mr")]
    pts, why = 5, []
    if ext and (ext[0]["slots"] >= 2 or other):
        pts = 55
        why.append("room for extraction and a non-extraction station, which is what wing mining missions need"
                   + (" (both on one body, with ground ports about 200 km apart)" if ext[0]["slots"] >= 2 and not other else ""))
    elif ext:
        pts = 25
        why.append("an extraction body, but only one slot: the guide wants a second, non-extraction station too")
    if pts > 5 and a["ring_reserve"] + sum(1 for s in ext if s["reserve"] in ("Pristine", "Major")):
        pts += 15
        why.append("pristine reserves lift the mining economy")
    if pts > 5 and (a["volcanic"] or a["geo"]):
        pts += 10
        why.append("volcanism or geology strengthens extraction")
    if pts == 5:
        why.append("no metal-rich surface with room for two stations")
    return min(100, pts), why


def score_bounty(a):
    pts, why = 0, []
    if a["ringed"]:
        pts += _cap(15 * a["ringed"], 45)
        why.append(f"{a['ringed']} ringed bod{'ies' if a['ringed'] > 1 else 'y'}: resource sites in the rings draw pirates")
    if a["slots"]:
        pts += _cap(5 * a["slots"], 25)
        why.append("slots for a military or contraband build (low security brings pirates)")
    why.append("low confidence: bounties follow the system's state and factions, which the game's data here cannot show")
    return min(100, pts), why


def score_population(a):
    pts, why = 0, []
    if a["elw"]:
        pts += _cap(30 * a["elw"], 60)
        why.append(f"{a['elw']} Earth-like world{'s' if a['elw'] > 1 else ''}: about 3 billion people on a large station")
    if a["ww"]:
        pts += _cap(18 * a["ww"], 36)
        why.append(f"{a['ww']} water world{'s' if a['ww'] > 1 else ''}: about 1.8 billion people on a large station")
    if a["terraformable"]:
        pts += _cap(6 * a["terraformable"], 18)
        why.append("terraformable bodies add slots and agriculture")
    if a["slots"]:
        pts += _cap(3 * a["slots"], 24)
    if a["star"] in GOOD_STARS:
        pts += 10
        why.append(f"a {a['star']}-class star, one of the guide's best for agriculture")
    elif a["star"] in ("O", "B", "M"):
        pts -= 5
        why.append(f"a {a['star']}-class star: fewer atmospheres or more ice, which hurts agriculture")
    return max(0, min(100, pts)), why


SCORERS = {"mining": score_mining, "hauling": score_hauling, "missions": score_missions, "bounty": score_bounty, "population": score_population}
WEIGHTS = {"mining": .2, "hauling": .2, "missions": .2, "bounty": .1, "population": .3}


def first_build(a: dict) -> str:
    if a["elw"] or a["ww"]:
        return "Start with a large (tier 3) orbital station: it carries the population of this world, as the guide advises, then add support around it."
    if a["slotted"] and any(s["kind"] in ("hmc", "mr") for s in a["slotted"]):
        return "A mining outpost (tier 1) or a ground port on the metal-rich body gives a clean extraction economy to build on."
    if a["slotted"]:
        return "A small starter outpost on the best surface, then work out the economy mix before adding a large station."
    return "No surface slots known: check the orbital slots in the galaxy map before committing."


def evaluate(system: str, bodies: list[dict], body_count: int | None, goal: str = "all") -> dict:
    a = analyse(bodies)
    scores, reasons = {}, {}
    for g, fn in SCORERS.items():
        scores[g], reasons[g] = fn(a)
    scores["all"] = round(sum(scores[g] * w for g, w in WEIGHTS.items()))
    reasons["all"] = [r for g in ("population", "mining", "missions") for r in reasons[g][:1]]
    total = body_count or None
    cov = min(1.0, a["known"] / total) if total else (0.5 if a["known"] >= 4 else 0.25 if a["known"] else 0.0)
    return {"system": system, "score": scores[goal], "scores": scores, "reasons": reasons[goal], "coverage": round(cov, 2),
            "bodies_known": a["known"], "body_count": total, "star": a["star"], "slots": a["slots"], "unknown_size": a["unknown_size"],
            "elw": a["elw"], "ww": a["ww"], "ringed": a["ringed"], "hint": first_build(a),
            "rank_score": round(scores[goal] * (0.6 + 0.4 * cov), 1)}


# ------------------------------------------------------------------ gathering what we know
def _row(r) -> dict:
    return dict(r)


def system_bodies(conn, system: str) -> list[dict]:
    """One row per body: the journal's, else EDSM's, else EDDN's."""
    best: dict[int, dict] = {}
    for r in conn.execute("SELECT * FROM bodies WHERE system=? COLLATE NOCASE", (system,)):
        r = _row(r)
        cur = best.get(r["body_id"])
        if r["kind"] and (cur is None or SOURCE_RANK[r["source"]] < SOURCE_RANK[cur["source"]]):
            best[r["body_id"]] = r
    out = list(best.values())
    # signals can sit on a different source's row than the scan: take the biggest we know
    for r in conn.execute("SELECT body_id, MAX(COALESCE(bio,0)) bio, MAX(COALESCE(geo,0)) geo FROM bodies WHERE system=? COLLATE NOCASE GROUP BY body_id", (system,)):
        if r["body_id"] in best:
            best[r["body_id"]]["bio"], best[r["body_id"]]["geo"] = r["bio"], r["geo"]
    return out


def coords(conn, name: str):
    r = conn.execute("SELECT x, y, z FROM systems WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    return (r["x"], r["y"], r["z"]) if r else None


def neighbours(conn, centre, ly: float):
    x, y, z = centre
    rows = conn.execute("SELECT name, x, y, z FROM systems WHERE x BETWEEN ? AND ? AND y BETWEEN ? AND ? AND z BETWEEN ? AND ?",
                        (x - ly, x + ly, y - ly, y + ly, z - ly, z + ly)).fetchall()
    out = [(r["name"], math.dist(centre, (r["x"], r["y"], r["z"]))) for r in rows]
    return sorted((n for n in out if n[1] <= ly), key=lambda n: n[1])


def plan(conn, start: str, ly: float = 15, goal: str = "all", edsm=None, fetch: int = 0, limit: int = 15) -> dict:
    """Rank the systems within `ly` of `start`. With an EDSM client, up to `fetch` systems lacking detail are asked for first."""
    c = coords(conn, start)
    asked = 0
    if c is None and edsm:
        name, did = edsm.system(conn, start)
        asked += did
        c = coords(conn, name) if name else None
    if c is None:
        return {"error": "unknown_start", "start": start}
    if edsm and conn.execute("SELECT COUNT(*) FROM systems WHERE x BETWEEN ? AND ? AND y BETWEEN ? AND ? AND z BETWEEN ? AND ?",
                             (c[0] - ly, c[0] + ly, c[1] - ly, c[1] + ly, c[2] - ly, c[2] + ly)).fetchone()[0] < 12:
        _, did = edsm.sphere(conn, start, ly)                  # one request lists the neighbourhood when we know hardly any of it
        asked += did
    near = neighbours(conn, c, ly)
    info = {r["name"].lower(): r for r in conn.execute("SELECT * FROM psys WHERE name IS NOT NULL")} if near else {}
    ranked, inhabited, nodata = [], [], []
    todo = []
    for name, d in near:
        ps = info.get(name.lower())
        if ps and (ps["population"] or 0) > 0:
            inhabited.append({"system": name, "ly": round(d, 1), "population": ps["population"]})
            continue
        bodies = system_bodies(conn, name)
        total = ps["body_count"] if ps else None
        if (not bodies or (total and len(bodies) < total)) and d > 0:
            todo.append((name, d))
        if not bodies:
            nodata.append({"system": name, "ly": round(d, 1)})
            continue
        r = evaluate(name, bodies, total, goal)
        r["ly"] = round(d, 1)
        ranked.append(r)
    if edsm and fetch:
        for name, d in todo[:fetch]:
            rows, did = edsm.bodies(conn, name)
            asked += did
        if todo[:fetch]:
            return dict(plan(conn, start, ly, goal, None, 0, limit), asked=asked, fetched=len(todo[:fetch]), edsm=True)
    ranked.sort(key=lambda r: -r["rank_score"])
    return {"start": start, "ly": ly, "goal": goal, "goals": GOALS, "results": ranked[:limit], "ranked": len(ranked),
            "nodata": nodata[:12], "nodata_count": len(nodata), "inhabited_count": len(inhabited), "inhabited": inhabited[:8],
            "asked": asked, "edsm": bool(edsm), "known_systems": len(near), "wanting": len(todo)}
