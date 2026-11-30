"""The fleet-carrier trade calculator, ported from the "Fleet Carrier Money Making" spreadsheet.

The scheme: freighters (other players, or you) haul a carrier's cargo between two stations.
For each of two commodities:
    profit per unit  = station sell price - station buy price
    carrier cut      = profit per unit x commission
    carrier sells to freighters at (station buy price + carrier cut)
    freighter's cut  = profit per unit - carrier cut
Commodity 1 goes station 1 -> station 2 and commodity 2 goes back, so every jump is loaded.

Same formulas and the same cell meanings as the sheet (cell names in the comments), so you can
check them against it. The Discord messages are the sheet's Messaging and Configuration texts.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

DEFAULTS: dict[str, Any] = {
    "commission": 10.0,          # percent                      (Summary!B4)
    "cargo": 15000,              # carrier cargo moved          (Summary!B5)
    "freighter_cargo": 752,      # one freighter's hold         (Summary!E4)
    "current_cargo": 0,          # already delivered/loaded     (Summary!F6)
    "system1": "", "station1": "",     # Summary!F3, G3
    "system2": "", "station2": "",     # Summary!I3, J3
    "arrival": None,             # epoch seconds of the next arrival   (Summary!K3)
    "state": "Start > 1",        # which status message to show        (Summary!J5)
    "cargo_auto": True,          # work "cargo moved" out from the carrier's free space (see space())
    "auto_state": True,          # follow the carrier's jumps to keep `state` up to date (see suggest_state())
    "c1": {"name": "", "buy": 0, "sell": 0},
    "c2": {"name": "", "buy": 0, "sell": 0},
}

COMMON_COMMODITIES = ["Agronomic Treatment", "Alexandrite", "Basic Medicines", "Bauxite", "Benitoite",
                      "Consumer Technology", "Food Cartridges", "Gold", "Grandidierite", "Low Temperature Diamonds",
                      "Moissanite", "Monazite", "Musgravite", "Osmium", "Painite", "Palladium", "Platinum",
                      "Power Generators", "Rhodplumsite", "Serendibite", "Silver", "Superconductors", "Tantalum",
                      "Tritium", "Void Opals", "Water Purifiers"]     # the sheet's Commodities tab (names only: prices go stale)

STATES = ["Start > 1", "Initial Load > 1", "Pending 1", "Transit 1 > 2", "Trade 1", "Pending 2",
          "Transit 2 > 1", "Trade 2 > Pending 1", "Ending Unload > 1", "Ending Unload > 2",
          "Initial Load Com 2"]


def _num(v, default=0.0) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def clean(params: dict | None) -> dict:
    """Fill in defaults and coerce types, so a half-typed form never breaks the maths."""
    p = json.loads(json.dumps(DEFAULTS))
    src = params or {}
    for k in ("commission", "cargo", "freighter_cargo", "current_cargo"):
        if k in src:
            p[k] = _num(src[k], 0.0)
    p["commission"] = min(max(p["commission"], 0.0), 100.0)
    p["cargo"] = max(p["cargo"], 0.0)
    p["freighter_cargo"] = max(p["freighter_cargo"], 0.0)
    for k in ("system1", "station1", "system2", "station2"):
        p[k] = str(src.get(k) or "")[:80]
    for k in ("c1", "c2"):
        c = src.get(k) or {}
        p[k] = {"name": str(c.get("name") or "")[:60],
                "buy": max(_num(c.get("buy")), 0.0), "sell": max(_num(c.get("sell")), 0.0)}
    arr = src.get("arrival")
    p["arrival"] = int(_num(arr)) if arr not in (None, "", 0) else None
    for k in ("cargo_auto", "auto_state"):
        p[k] = bool(src[k]) if k in src else DEFAULTS[k]
    p["state"] = src.get("state") if src.get("state") in STATES else DEFAULTS["state"]
    return p


def _commodity(buy: float, sell: float, rate: float, cargo: float, carrier_buys: float | None = None,
               carrier_sells: float | None = None) -> dict:
    """`carrier_buys` / `carrier_sells` are the carrier's real order prices when we have read them from Frontier
    (the game does not always let you enter the exact figure); otherwise the planned ones are used."""
    unit = sell - buy                       # E18
    planned = buy + unit * rate             # B9: what the carrier should sell at
    pay = buy if carrier_buys is None else carrier_buys
    ask = planned if carrier_sells is None else carrier_sells
    cut = ask - pay                         # F18, from the real prices when known
    freighter = unit - cut                  # G18
    return {"buy": buy, "sell": sell, "profit_unit": unit, "carrier_cut": cut, "freighter_cut": freighter,
            "carrier_sells_at": ask, "carrier_buys_at": pay, "planned_sells_at": planned,
            "actual": carrier_buys is not None or carrier_sells is not None,
            "carrier_profit": cut * cargo,                         # B10
            "freighter_profit": freighter * cargo}                 # E10


# ------------------------------------------------------------------ carrier space
TOTAL_SPACE = 25000          # every fleet carrier holds this much
TRITIUM_MIN = 1000           # the fuel tank: always keep room for a full one


def _i(v) -> int:
    try:
        return max(int(v), 0)
    except (TypeError, ValueError):
        return 0


def space(carrier: dict | None, frontier: dict | None) -> dict | None:
    """How much cargo the carrier can be asked to move.

    total - what services take (crew, ship packs, module packs: fixed) - tritium room.
    Tritium room is the larger of a tritium purchase order and a full tank (1,000 t), so there is
    always space for fuel even when no order has been placed. What is in the hold right now is not
    taken off: that is the stock we are about to move. Frontier's figures (a reading through EDMC) are
    used when there is one, the journal's last CarrierStats otherwise."""
    if not carrier and not frontier:
        return None
    car, cap = carrier or {}, (frontier or {}).get("capacity") or {}
    use_f = bool(cap) and any(cap.get(k) is not None for k in ("crew", "shipPacks", "modulePacks"))
    if use_f:
        crew, ships, mods = _i(cap.get("crew")), _i(cap.get("shipPacks")), _i(cap.get("modulePacks"))
        free, source, when = cap.get("freeSpace"), "Frontier", (frontier or {}).get("ts")
        fuel = (frontier or {}).get("fuel")
    else:
        crew, ships, mods = _i(car.get("crew_space")), _i(car.get("ship_packs")), _i(car.get("module_packs"))
        free, source, when = car.get("free_space"), "journal", car.get("ts")
        fuel = car.get("fuel")
    if not use_f and car.get("capacity") is None and car.get("crew_space") is None:
        return None                          # no reading of any kind yet
    total = _i(car.get("capacity")) or TOTAL_SPACE
    order = sum(_i(o.get("qty")) for o in car.get("orders") or []
                if o.get("kind") == "buy" and str(o.get("commodity", "")).strip().lower() == "tritium")
    tritium = max(order, TRITIUM_MIN)
    services = crew + ships + mods
    return {"total": total, "services": services, "crew": crew, "ship_packs": ships, "module_packs": mods,
            "tritium": tritium, "tritium_order": order, "fuel": fuel, "free": free,
            "amount": max(total - services - tritium, 0), "source": source, "ts": when}


# ------------------------------------------------------------------ following the carrier
def _same(a, b) -> bool:
    return bool(a) and bool(b) and str(a).strip().lower() == str(b).strip().lower()


def norm(name) -> str:
    """Frontier writes 'lowtemperaturediamonds', the game 'Low Temperature Diamonds': compare letters only."""
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


LOADED = 0.95            # the leg's cargo counts as loaded once this much of the planned amount is in stock


def loaded(p: dict, where: dict, side: int) -> bool:
    """Is the cargo for the leg leaving this side in the hold? Only a Frontier reading taken in this system counts."""
    stock = where.get("stock") or {}
    name = norm(p["c1" if side == 1 else "c2"]["name"])
    target = where.get("target") or 0
    return bool(name and target and where.get("stock_system") and stock.get(name, 0) >= LOADED * target)


def suggest_state(p: dict, where: dict | None) -> tuple[str, int | None] | None:
    """The status the carrier's position implies, or None to leave it alone.

    `where` = {system, jump_to, jump_at (epoch)}. A jump booked to one of the route's systems means it is in
    transit to it; sitting in a route system means it has arrived (or is still there)."""
    if not where:
        return None
    s1, s2, cur = p["system1"], p["system2"], p["state"]
    here, dest = where.get("system"), where.get("jump_to")
    if dest and not _same(dest, here):
        if _same(dest, s1):
            return ("Start > 1" if cur == "Start > 1" else "Transit 2 > 1"), where.get("jump_at")
        if _same(dest, s2):
            return "Transit 1 > 2", where.get("jump_at")
        return None
    if _same(here, s1):
        if cur in ("Transit 2 > 1", "Start > 1", "Initial Load > 1", "Trade 2 > Pending 1") and loaded(p, where, 1):
            return "Pending 1", None                       # loaded and waiting to leave
        if cur in ("Initial Load > 1", "Pending 1", "Trade 2 > Pending 1", "Ending Unload > 1"):
            return cur, None
        return ("Trade 2 > Pending 1" if cur == "Transit 2 > 1" else
                "Initial Load > 1" if cur in ("Start > 1", "Initial Load Com 2") else "Pending 1"), None
    if _same(here, s2):
        if cur in ("Transit 1 > 2", "Trade 1", "Initial Load Com 2") and loaded(p, where, 2):
            return "Pending 2", None
        if cur in ("Trade 1", "Pending 2", "Ending Unload > 2", "Initial Load Com 2"):
            return cur, None
        return ("Trade 1" if cur == "Transit 1 > 2" else "Pending 2"), None
    return None


def _order(frontier, kind: str, name: str):
    rows = (frontier or {}).get("sales" if kind == "sell" else "purchases") or []
    return next((x for x in rows if norm(x.get("name")) == norm(name)), None)


def instructions(result: dict, where: dict | None, frontier: dict | None) -> dict:
    """What to do, in order, and how far along the carrier is.

    The carrier buys the commodity that loads at a station (freighters bring it from the station market at cost)
    and sells the one that has just arrived (freighters take it to the other station)."""
    p = result["params"]
    a, b = result["commodities"]
    s1, s2 = p["system1"], p["system2"]
    cargo = int(p["cargo"])
    where = where or {}
    here, dest = where.get("system"), where.get("jump_to")
    fside = None
    if frontier:
        fsys = frontier.get("system") or here
        fside = 1 if _same(fsys, s1) else 2 if _same(fsys, s2) else None

    def market(side: int) -> dict:
        st, load, arr = (p["station1"], a, b) if side == 1 else (p["station2"], b, a)
        loadn, arrn = (p["c1"]["name"], p["c2"]["name"]) if side == 1 else (p["c2"]["name"], p["c1"]["name"])
        lines = []
        for kind, name, price, text in (
                ("sell", arrn, arr["carrier_sells_at"], f"Sell order: {arrn or 'commodity'} at {n(arr['carrier_sells_at'])} Cr, {n(cargo)} t (what arrived on the carrier)"),
                ("buy", loadn, load["carrier_buys_at"], f"Purchase order: {loadn or 'commodity'} at {n(load['carrier_buys_at'])} Cr, {n(cargo)} t (freighters load it here)")):
            status, note = None, None
            if fside == side and name:
                o = _order(frontier, kind, name)
                if not o:
                    status = "todo"
                elif o.get("price") is not None and abs(o["price"] - price) > 1:
                    status, note = "differs", f"set at {n(o['price'])} Cr"
                else:
                    status = "done"
            lines.append({"text": text, "status": status, "note": note})
        return {"kind": "market", "side": side, "title": f"At {st or 'station ' + str(side)} ({(s1 if side == 1 else s2) or 'system'})",
                "lines": lines}

    steps = [{"kind": "jump", "side": 1, "text": f"Jump the carrier to {s1 or 'system 1'}"},
             market(1),
             {"kind": "jump", "side": 2, "text": f"Jump the carrier to {s2 or 'system 2'}"},
             market(2),
             {"kind": "jump", "side": 1, "text": f"Jump back to {s1 or 'system 1'} and repeat"}]
    now = 0
    if dest and _same(dest, s2):
        now = 2
    elif dest and _same(dest, s1):
        now = 4 if _same(here, s2) else 0
    elif _same(here, s1):
        now = 1
    elif _same(here, s2):
        now = 3
    for i, st in enumerate(steps):
        st["state"] = "now" if i == now else "done" if i < now else "next"
    return {"steps": steps, "now": now, "here": here, "booked": dest, "ts": (frontier or {}).get("ts")}


def full_message(m: dict) -> str:
    """The one Discord post: status, both trades and the summary (Discord allows 2,000 characters)."""
    text = "\n".join(x for x in (m["status"], m["trade1"], m["trade2"], m["summary"]) if x)
    return text if len(text) <= 2000 else text[:1997] + "..."


def actual_key(p: dict) -> str:
    return "|".join(norm(x) for x in (p["c1"]["name"], p["c2"]["name"], p["system1"], p["system2"]))


def observe_actual(p: dict, frontier: dict | None, prev: dict | None) -> dict:
    """Remember the carrier's real order prices from a Frontier reading taken at one of the two systems.

    At system 1 the carrier sells what arrived (commodity 2) and buys what loads (commodity 1); at system 2 the other way."""
    prev = prev if prev and prev.get("key") == actual_key(p) else {"key": actual_key(p), "c1": {}, "c2": {}, "ts": None}
    if not frontier or not p["c1"]["name"] or not p["c2"]["name"]:
        return prev
    here = frontier.get("system")
    side = 1 if _same(here, p["system1"]) else 2 if _same(here, p["system2"]) else None
    if side is None or frontier.get("ts") == prev.get("ts"):
        return prev
    sales = {norm(x.get("name")): x for x in frontier.get("sales") or []}
    buys = {norm(x.get("name")): x for x in frontier.get("purchases") or []}
    arriving, leaving = ("c2", "c1") if side == 1 else ("c1", "c2")
    out = {"key": prev["key"], "c1": dict(prev["c1"]), "c2": dict(prev["c2"]), "ts": frontier.get("ts")}
    sale = sales.get(norm(p[arriving]["name"]))
    if sale and sale.get("price"):
        out[arriving]["sell"] = sale["price"]
    buy = buys.get(norm(p[leaving]["name"]))
    if buy and buy.get("price"):
        out[leaving]["buy"] = buy["price"]
    return out


def calculate(params: dict | None, sp: dict | None = None, actual: dict | None = None) -> dict:
    p = clean(params)
    if p["cargo_auto"] and sp:
        p["cargo"] = float(sp["amount"])
    rate, cargo, cap = p["commission"] / 100.0, p["cargo"], p["freighter_cargo"]
    act = actual if actual and actual.get("key") == actual_key(p) else {}
    a = _commodity(p["c1"]["buy"], p["c1"]["sell"], rate, cargo, (act.get("c1") or {}).get("buy"), (act.get("c1") or {}).get("sell"))
    b = _commodity(p["c2"]["buy"], p["c2"]["sell"], rate, cargo, (act.get("c2") or {}).get("buy"), (act.get("c2") or {}).get("sell"))
    pool = (a["profit_unit"] + b["profit_unit"]) * cargo                       # B6: what the stations pay out
    carrier_total = a["carrier_profit"] + b["carrier_profit"]                  # B15
    freighter_total = a["freighter_profit"] + b["freighter_profit"]            # E15
    # Freighter, per unit: selling to the carrier at the price it paid nets 0 (B41); the leg that
    # buys from the carrier and sells to the station nets both freighter cuts (B42).
    leg_to_carrier = (-(a["buy"] + b["buy"])) + (a["carrier_buys_at"] + b["carrier_buys_at"])   # B41
    leg_to_station = -(a["carrier_sells_at"] + b["carrier_sells_at"]) + (a["sell"] + b["sell"])   # B42
    trips = cargo / cap if cap else 0.0                                        # A24
    remaining = cargo - p["current_cargo"]                                     # G6
    return {
        "params": p,
        "space": sp,
        "actual": bool(a["actual"] or b["actual"]),
        "commodities": [a, b],
        "pool": pool,
        "carrier_total": carrier_total,
        "freighter_total": freighter_total,
        "freighter_share": (leg_to_carrier + leg_to_station) * cargo / pool if pool else 0.0,   # E7
        "trips": trips,
        "remaining": remaining,
        "freighter_trip_avg": (leg_to_carrier + leg_to_station) / 2 * cap,     # E5
        "freighter_trip_station": leg_to_station * cap,                        # E6
        "breakdown": {                                                         # the sheet's lower tables, per unit and total
            "station": {"buy": -(a["buy"] + b["buy"]), "sell": a["sell"] + b["sell"]},
            "carrier": {"buys_from_freighters": -(a["buy"] + b["buy"]),
                        "sells_to_freighters": a["carrier_sells_at"] + b["carrier_sells_at"]},
        },
        "messages": messages(p, a, b, carrier_total, freighter_total),
    }


# ------------------------------------------------------------------ Excel-style text
def n(x: float) -> str:
    """TEXT(x, "#,###"): rounded, thousands separators (the sheet shows nothing for 0; we show 0)."""
    return f"{int(math.floor(abs(x) + 0.5)) * (1 if x >= 0 else -1):,}"


def _loc(station: str, system: str) -> str:
    # The sheet's headings say System | Station, but its data (Levi-Strauss Hub | BD+43 2989) is station first,
    # and so is its output: "Station|__System__". We follow the data.
    return f"{station}|__{system}__"


def messages(p: dict, a: dict, b: dict, carrier_total: float, freighter_total: float) -> dict:
    c1, c2 = p["c1"]["name"], p["c2"]["name"]
    l1, l2 = _loc(p["station1"], p["system1"]), _loc(p["station2"], p["system2"])
    pct = f"{round(p['commission'])}%"
    arr = p["arrival"]
    when = f"<t:{arr}> <t:{arr}:R>" if arr else "(set an arrival time)"
    transit1 = f"__**CURRENTLY IN TRANSIT to:**__ {l1}, Anticipated arrival on {when}"
    cargo = int(p["cargo"]) if float(p["cargo"]).is_integer() else p["cargo"]
    trade1 = (f"__**Trade 1:**__ {l1} > **{c1}: {n(a['buy'])}Cr** - Deliver to "
              f"{l2} > **{c1}: {n(a['sell'])}Cr** with a carrier commission rate of: **{pct}** "
              f"for an anticipated profit of **~{n(a['freighter_cut'])}Cr** per unit or **~{n(a['freighter_profit'])} Cr** total.")
    trade2 = (f"__**Trade 2:**__ {l2} > **{c2}: {n(b['buy'])}Cr** - Deliver to "
              f"{l1} > **{c2}: {n(b['sell'])}Cr** with a carrier commission rate of: **{pct}** "
              f"for an anticipated profit of **~{n(b['freighter_cut'])}Cr** per unit or **~{n(b['freighter_profit'])} Cr** total.")
    summary = (f"**{cargo}** Cargo for a total anticipated Freighter(s) profit: **~{n(freighter_total)}Cr** "
               f"and Carrier commission: **~{n(carrier_total)}Cr**.")
    status = {
        "Start > 1": transit1,
        "Initial Load > 1": f"__**INITIAL LOADING:**__ **{c1}** for **{n(a['buy'])}Cr** from {l1}.",
        "Pending 1": f"__**CURRENTLY INACTIVE/PENDING**__ parked at: {l1}.",
        "Transit 1 > 2": f"__**CURRENTLY IN TRANSIT to:**__ {l2}, Anticipated arrival on {when}",
        "Trade 1": (f"__**CURRENTLY UNLOADING:**__ **{c1}** for **~{n(a['freighter_cut'])}Cr** per unit at __{l2}. "
                    f"__**LOADING:**__ **{c2}:** **~{n(b['buy'])}Cr**."),
        "Pending 2": f"__**CURRENTLY INACTIVE/PENDING**__ parked at: {l2}.",
        "Transit 2 > 1": transit1,
        "Trade 2 > Pending 1": (f"__**CURRENTLY UNLOADING:**__ **{c2}** for **~{n(b['freighter_cut'])}Cr** profit per unit at "
                                f"__{l1}. __**LOADING:**__ **{c1}:** **~{n(a['buy'])}Cr**."),
        "Ending Unload > 1": f"__**FINAL UNLOADING:**__ **{c2}** for **{n(b['sell'])}Cr** to {l1}.",
        "Ending Unload > 2": f"__**FINAL UNLOADING:**__ **{c1}** for **{n(a['sell'])}Cr** to {l2}.",
        "Initial Load Com 2": f"__**INITIAL LOADING:**__ **{c2}** for **{n(b['buy'])}Cr** from {l2}.",
    }
    return {"trade1": trade1, "trade2": trade2, "summary": summary, "status": status[p["state"]],
            "all_status": status}
