"""Your fleet carrier: status, its own money ledger, jumps and trade orders.

The journal only tells us a carrier's balance at certain moments (CarrierStats when you open
the management screen, CarrierFinance, and every CarrierBankTransfer). It does NOT log what the
carrier earns from freighters or pays for upkeep. So the ledger is built like the wallet one:

  * Deposits and withdrawals are exact (CarrierBankTransfer).
  * Whatever else changed the balance between two readings is recorded as one inferred line,
    "Income (inferred)" if it went up or "Upkeep & costs (inferred)" if it went down.

That keeps the graph truthful even though the split between commission, upkeep and services
can't be known.
"""
from __future__ import annotations

import json

from ..journal import Context, on

INCOME = "Income (inferred)"
UPKEEP = "Upkeep & costs (inferred)"


def _i(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _row(ctx: Context, cid: int):
    return ctx.conn.execute("SELECT * FROM carrier WHERE cmdr=? AND carrier_id=?", (ctx.cmdr, cid)).fetchone()


def _ensure(ctx: Context, cid: int, ts: str) -> None:
    ctx.conn.execute("INSERT OR IGNORE INTO carrier(cmdr, carrier_id, ts) VALUES(?,?,?)", (ctx.cmdr, cid, ts))


def _line(ctx: Context, cid: int, e: dict, event: str, category: str, amount: int,
          balance: int | None, note: str | None = None) -> None:
    ctx.conn.execute("""INSERT INTO carrier_ledger(cmdr, carrier_id, ts, event, category, amount, balance, note)
                        VALUES(?,?,?,?,?,?,?,?)""",
                     (ctx.cmdr, cid, e["timestamp"], event, category, amount, balance, note))


def observe(ctx: Context, cid: int, e: dict, balance: int | None, transfer: int = 0, note: str | None = None) -> None:
    """Record a balance reading. `transfer` is the part we can explain (+deposit, -withdrawal)."""
    if balance is None:
        return
    _ensure(ctx, cid, e["timestamp"])
    last = _row(ctx, cid)["balance"]
    if last is None:
        if transfer:
            _line(ctx, cid, e, e["event"], "Deposit" if transfer > 0 else "Withdrawal", transfer, balance, note)
        else:
            _line(ctx, cid, e, e["event"], "Balance check", 0, balance, "First reading of this carrier")
    else:
        rest = balance - last - transfer
        if rest:
            # place the inferred change just before the transfer so the running balance reads right
            mid = last + rest
            _line(ctx, cid, e, e["event"], INCOME if rest > 0 else UPKEEP, rest, mid,
                  "Everything else that changed the balance since the last reading")
        if transfer:
            _line(ctx, cid, e, e["event"], "Deposit" if transfer > 0 else "Withdrawal", transfer, balance, note)
        elif not rest:
            return          # unchanged: nothing worth a line
    ctx.conn.execute("UPDATE carrier SET balance=? WHERE cmdr=? AND carrier_id=?", (balance, ctx.cmdr, cid))


@on("CarrierStats")
def stats(ctx: Context, e: dict) -> None:
    cid = e.get("CarrierID")
    if cid is None:
        return
    _ensure(ctx, cid, e["timestamp"])
    sp, fin = e.get("SpaceUsage") or {}, e.get("Finance") or {}
    taxes = {k[len("TaxRate_"):]: v for k, v in fin.items() if k.startswith("TaxRate_")}
    ctx.conn.execute("""UPDATE carrier SET name=?, callsign=?, docking=?, notorious=?, fuel=?, jump_range=?,
        capacity=?, cargo=?, cargo_reserved=?, crew_space=?, ship_packs=?, module_packs=?, free_space=?,
        reserve=?, available=?, reserve_pct=?, taxes=?, crew=?, decommission=?, ts=?
        WHERE cmdr=? AND carrier_id=?""",
                     (e.get("Name"), e.get("Callsign"), e.get("DockingAccess"),
                      1 if e.get("AllowNotorious") else 0, e.get("FuelLevel"), e.get("JumpRangeMax"),
                      sp.get("TotalCapacity"), sp.get("Cargo"), sp.get("CargoSpaceReserved"), sp.get("Crew"),
                      sp.get("ShipPacks"), sp.get("ModulePacks"), sp.get("FreeSpace"),
                      fin.get("ReserveBalance"), fin.get("AvailableBalance"), fin.get("ReservePercent"),
                      json.dumps(taxes), json.dumps([{"role": c.get("CrewRole"), "on": bool(c.get("Activated")),
                                                      "name": c.get("CrewName")} for c in e.get("Crew") or []]),
                      1 if e.get("PendingDecommission") else 0, e["timestamp"], ctx.cmdr, cid))
    observe(ctx, cid, e, _i(fin.get("CarrierBalance")))


@on("CarrierFinance")
def finance(ctx: Context, e: dict) -> None:
    cid = e.get("CarrierID")
    if cid is None:
        return
    _ensure(ctx, cid, e["timestamp"])
    taxes = {k[len("TaxRate_"):]: v for k, v in e.items() if k.startswith("TaxRate_")}
    ctx.conn.execute("UPDATE carrier SET reserve=?, available=?, reserve_pct=?, taxes=? WHERE cmdr=? AND carrier_id=?",
                     (e.get("ReserveBalance"), e.get("AvailableBalance"), e.get("ReservePercent"),
                      json.dumps(taxes), ctx.cmdr, cid))
    observe(ctx, cid, e, _i(e.get("CarrierBalance")))


@on("CarrierBankTransfer")
def bank_transfer(ctx: Context, e: dict) -> None:
    cid = e.get("CarrierID")
    if cid is None:
        return
    dep, wd = _i(e.get("Deposit")) or 0, _i(e.get("Withdraw")) or 0
    observe(ctx, cid, e, _i(e.get("CarrierBalance")), transfer=dep - wd,
            note="From your wallet" if dep else "To your wallet")


@on("CarrierBuy")
def buy(ctx: Context, e: dict) -> None:
    cid = e.get("CarrierID")
    if cid is None:
        return
    _ensure(ctx, cid, e["timestamp"])
    # A brand-new carrier starts with an empty bank, so its graph starts at zero.
    ctx.conn.execute("UPDATE carrier SET callsign=COALESCE(?, callsign), system=COALESCE(?, system), balance=0 "
                     "WHERE cmdr=? AND carrier_id=?", (e.get("Callsign"), e.get("Location"), ctx.cmdr, cid))
    _line(ctx, cid, e, "CarrierBuy", "Purchase", 0, 0, f"Bought for {_i(e.get('Price')) or 0:,} credits")


@on("CarrierJump")
def jump(ctx: Context, e: dict) -> None:
    cid = e.get("MarketID")
    row = _row(ctx, cid) if cid is not None else None
    if not row:
        return          # someone else's carrier
    ctx.conn.execute("UPDATE carrier SET system=?, jump_to=NULL, jump_at=NULL WHERE cmdr=? AND carrier_id=?",
                     (e.get("StarSystem"), ctx.cmdr, cid))
    _line(ctx, cid, e, "CarrierJump", "Jump", 0, row["balance"], f"Jumped to {e.get('StarSystem')}")


@on("CarrierJumpRequest")
def jump_request(ctx: Context, e: dict) -> None:
    """A jump has been booked: remember where and when, until it happens or is cancelled."""
    cid = e.get("CarrierID")
    if cid is not None and _row(ctx, cid):
        ctx.conn.execute("UPDATE carrier SET jump_to=?, jump_at=? WHERE cmdr=? AND carrier_id=?",
                         (e.get("SystemName"), e.get("DepartureTime"), ctx.cmdr, cid))


@on("CarrierJumpCancelled")
def jump_cancelled(ctx: Context, e: dict) -> None:
    cid = e.get("CarrierID")
    if cid is not None and _row(ctx, cid):
        ctx.conn.execute("UPDATE carrier SET jump_to=NULL, jump_at=NULL WHERE cmdr=? AND carrier_id=?", (ctx.cmdr, cid))


@on("CarrierCrewServices")
def crew_services(ctx: Context, e: dict) -> None:
    """Installing or changing a service costs credits, but the journal doesn't say how much. We log
    the action here, and the balance drop shows up as the inferred line that follows."""
    cid = e.get("CarrierID")
    row = _row(ctx, cid) if cid is not None else None
    if not row:
        return
    who = f" ({e['CrewName']})" if e.get("CrewName") else ""
    _line(ctx, cid, e, "CarrierCrewServices", "Services", 0, row["balance"],
          f"{e.get('Operation', 'Changed')} {e.get('CrewRole', 'service')}{who}")


@on("CarrierLocation")
def location(ctx: Context, e: dict) -> None:
    cid = e.get("CarrierID")
    if cid is not None and _row(ctx, cid):
        ctx.conn.execute("UPDATE carrier SET system=? WHERE cmdr=? AND carrier_id=?",
                         (e.get("StarSystem"), ctx.cmdr, cid))


@on("CarrierDepositFuel")
def deposit_fuel(ctx: Context, e: dict) -> None:
    cid = e.get("CarrierID")
    if cid is not None and _row(ctx, cid) and e.get("Total") is not None:
        ctx.conn.execute("UPDATE carrier SET fuel=? WHERE cmdr=? AND carrier_id=?", (e["Total"], ctx.cmdr, cid))


@on("CarrierBuy")
def buy_clears_orders(ctx: Context, e: dict) -> None:
    """A newly bought carrier has no orders; anything left from one you had before is stale."""
    ctx.conn.execute("DELETE FROM carrier_orders WHERE cmdr=?", (ctx.cmdr,))


@on("CarrierTradeOrder")
def trade_order(ctx: Context, e: dict) -> None:
    cid = e.get("CarrierID")
    name = e.get("Commodity_Localised") or e.get("Commodity")
    if cid is None or not name:
        return
    c = ctx.conn
    c.execute("DELETE FROM carrier_orders WHERE cmdr=? AND carrier_id=? AND commodity=? AND black=?",
              (ctx.cmdr, cid, name, 1 if e.get("BlackMarket") else 0))
    if e.get("CancelTrade"):
        return
    for field, kind in (("PurchaseOrder", "buy"), ("SaleOrder", "sell")):
        if e.get(field):
            c.execute("INSERT OR REPLACE INTO carrier_orders(cmdr, carrier_id, commodity, kind, qty, price, black, ts) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (ctx.cmdr, cid, name, kind, e[field], e.get("Price"), 1 if e.get("BlackMarket") else 0, e["timestamp"]))
