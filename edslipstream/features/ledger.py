"""Finances.

Two views of money, kept separate on purpose:
  * ledger   - actual credits moving in or out of your wallet (like a bank statement)
  * earnings - value you *earned*, used for hourly income. Bounties and combat bonds count
               when you hand the voucher in (until then they wait in `vouchers` as "pending");
               trade counts profit.

Every LoadGame tells us the true balance. If our running total disagrees (an event we
don't model yet, crew wages, ...), an "Unaccounted" ledger line makes up the difference,
so the balance graph is always anchored to the truth.
"""
from __future__ import annotations

import re

from ..journal import Context, on


def _i(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def add_ledger(ctx: Context, e: dict, category: str, amount: int, note: str | None = None) -> None:
    if not amount:
        return
    c = ctx.conn
    row = c.execute("SELECT credits FROM commanders WHERE name=?", (ctx.cmdr,)).fetchone()
    bal = row["credits"] if row else None
    if bal is not None:
        bal += amount
        c.execute("UPDATE commanders SET credits=? WHERE name=?", (bal, ctx.cmdr))
    c.execute("INSERT INTO ledger(cmdr, ts, event, category, amount, balance, note) VALUES(?,?,?,?,?,?,?)",
              (ctx.cmdr, e["timestamp"], e["event"], category, amount, bal, note))


def add_earning(ctx: Context, e: dict, category: str, amount: int, note: str | None = None) -> None:
    if amount <= 0:
        return
    ctx.conn.execute("INSERT INTO earnings(cmdr, ts, category, amount, note) VALUES(?,?,?,?,?)",
                     (ctx.cmdr, e["timestamp"], category, amount, note))


@on("LoadGame")
def balance_snapshot(ctx: Context, e: dict) -> None:
    if "Credits" not in e:
        return
    true_bal = _i(e["Credits"])
    c = ctx.conn
    row = c.execute("SELECT credits FROM commanders WHERE name=?", (ctx.cmdr,)).fetchone()
    est = row["credits"] if row else None
    if est is not None and est != true_bal:
        c.execute("INSERT INTO ledger(cmdr, ts, event, category, amount, balance, note) VALUES(?,?,?,?,?,?,?)",
                  (ctx.cmdr, e["timestamp"], "LoadGame", "Unaccounted", true_bal - est, true_bal,
                   "Difference between tracked and actual balance at login"))
    c.execute("UPDATE commanders SET credits=? WHERE name=?", (true_bal, ctx.cmdr))
    c.execute("INSERT INTO ledger(cmdr, ts, event, category, amount, balance, note) VALUES(?,?,?,?,?,?,?)",
              (ctx.cmdr, e["timestamp"], "LoadGame", "Balance check", 0, true_bal, None))


# ------------------------------------------------------------------ income
@on("MarketSell")
def market_sell(ctx, e):
    total = _i(e.get("TotalSale"))
    name = e.get("Type_Localised") or e.get("Type")
    add_ledger(ctx, e, "Trade", total, f"Sold {e.get('Count')} {name}")
    cost_basis = _i(e.get("AvgPricePaid")) * _i(e.get("Count"))
    if cost_basis == 0:
        add_earning(ctx, e, "Mining & salvage", total, name)
    else:
        add_earning(ctx, e, "Trade", total - cost_basis, name)


@on("MarketBuy")
def market_buy(ctx, e):
    add_ledger(ctx, e, "Trade", -_i(e.get("TotalCost")),
               f"Bought {e.get('Count')} {e.get('Type_Localised') or e.get('Type')}")


VOUCHER_CATEGORY = {"bounty": "Bounties", "CombatBond": "Combat bonds", "trade": "Trade",
                    "settlement": "Settlements", "scannable": "Data", "codex": "Exploration"}


COMBAT_MISSION = re.compile(r"massacre|assassin|destroy|kill|hunt", re.I)     # mission names (Mission_Massacre_..., Mission_Assassinate_...)


def _factions_of(e: dict) -> list[str]:
    """Which factions a RedeemVoucher paid: the 'Factions' list when there is one, else 'Faction'."""
    names = [f.get("Faction") for f in e.get("Factions") or [] if isinstance(f, dict) and f.get("Faction")]
    if not names and e.get("Faction"):
        names = [e["Faction"]]
    return names


@on("RedeemVoucher")
def redeem_voucher(ctx, e):
    typ = e.get("Type", "")
    cat = VOUCHER_CATEGORY.get(typ, typ.title() or "Vouchers")
    add_ledger(ctx, e, cat, _i(e.get("Amount")), f"Redeemed {typ} vouchers" +
               (f" ({e.get('Faction')})" if e.get("Faction") else ""))
    add_earning(ctx, e, cat, _i(e.get("Amount")))          # bounties and bonds count now, not at the kill
    kind = {"bounty": "bounty", "CombatBond": "bond"}.get(typ)
    if kind:
        names = _factions_of(e)
        q = "UPDATE vouchers SET redeemed_ts=? WHERE cmdr=? AND kind=? AND redeemed_ts IS NULL"
        if names:
            ctx.conn.execute(q + " AND faction IN (%s)" % ",".join("?" * len(names)), (e["timestamp"], ctx.cmdr, kind, *names))
        else:
            ctx.conn.execute(q, (e["timestamp"], ctx.cmdr, kind))


@on("Bounty")
def bounty(ctx, e):
    rewards = [r for r in e.get("Rewards") or [] if isinstance(r, dict) and _i(r.get("Reward")) > 0]
    if not rewards:
        amt = _i(e.get("TotalReward") or e.get("Reward"))
        rewards = [{"Faction": e.get("Faction") or e.get("VictimFaction"), "Reward": amt}] if amt > 0 else []
    for r in rewards:
        ctx.conn.execute("INSERT INTO vouchers(cmdr, ts, kind, faction, amount) VALUES(?,?,?,?,?)",
                         (ctx.cmdr, e["timestamp"], "bounty", r.get("Faction"), _i(r.get("Reward"))))


@on("FactionKillBond")
def kill_bond(ctx, e):
    amt = _i(e.get("Reward"))
    if amt > 0:
        ctx.conn.execute("INSERT INTO vouchers(cmdr, ts, kind, faction, amount) VALUES(?,?,?,?,?)",
                         (ctx.cmdr, e["timestamp"], "bond", e.get("AwardingFaction") or e.get("VictimFaction"), amt))


@on("Died")
def died(ctx, e):
    """Remember what was still unclaimed when you died ('what could have been')."""
    from .. import queries
    p = queries.pending(ctx.conn, ctx.cmdr, None, now=queries.parse_ts(e["timestamp"]))
    ctx.set_state("last_death", {"vouchers": p["vouchers"], "missions": p["missions"]}, e["timestamp"])
    ctx.conn.execute("UPDATE vouchers SET lost_ts=? WHERE cmdr=? AND redeemed_ts IS NULL AND lost_ts IS NULL", (e["timestamp"], ctx.cmdr))     # gone with the ship


@on("MissionCompleted")
def mission_completed(ctx, e):
    title = e.get("LocalisedName") or e.get("Name")
    reward = _i(e.get("Reward"))
    cat = "Combat missions" if COMBAT_MISSION.search(str(e.get("Name") or "")) else "Missions"
    add_ledger(ctx, e, cat, reward, title)
    add_earning(ctx, e, cat, reward, title)
    if e.get("Donated"):
        add_ledger(ctx, e, "Donations", -_i(e.get("Donated")), title)


@on("SellExplorationData", "MultiSellExplorationData")
def sell_exploration(ctx, e):
    total = _i(e.get("TotalEarnings") or (_i(e.get("BaseValue")) + _i(e.get("Bonus"))))
    add_ledger(ctx, e, "Exploration", total, "Cartographic data")
    add_earning(ctx, e, "Exploration", total)


@on("SellOrganicData")
def sell_organic(ctx, e):
    total = sum(_i(b.get("Value")) + _i(b.get("Bonus")) for b in e.get("BioData", []))
    add_ledger(ctx, e, "Exobiology", total, "Organic data")
    add_earning(ctx, e, "Exobiology", total)


SIMPLE_INCOME = {
    # event: (field, category)
    "CommunityGoalReward": ("Reward", "Community goals"),
    "SearchAndRescue": ("Reward", "Search & rescue"),
    "PowerplaySalary": ("Amount", "Powerplay"),
    "SellMicroResources": ("Price", "On foot"),
    "SellSuit": ("Price", "On foot"),
    "SellWeapon": ("Price", "On foot"),
}

SIMPLE_INCOME_LEDGER_ONLY = {
    "ShipyardSell": ("ShipPrice", "Ships"),
    "SellShipOnRebuy": ("ShipPrice", "Ships"),
    "ModuleSell": ("SellPrice", "Outfitting"),
    "ModuleSellRemote": ("SellPrice", "Outfitting"),
    "SellDrones": ("TotalSale", "Limpets"),
}

SIMPLE_COSTS = {
    "ShipyardBuy": ("ShipPrice", "Ships"),
    "ShipyardTransfer": ("TransferPrice", "Ships"),
    "ModuleBuy": ("BuyPrice", "Outfitting"),
    "FetchRemoteModule": ("TransferCost", "Outfitting"),
    "BuyAmmo": ("Cost", "Rearm"),
    "Repair": ("Cost", "Repairs"),
    "RepairAll": ("Cost", "Repairs"),
    "RefuelAll": ("Cost", "Fuel"),
    "RefuelPartial": ("Cost", "Fuel"),
    "RestockVehicle": ("Cost", "Rearm"),
    "BuyDrones": ("TotalCost", "Limpets"),
    "PayFines": ("Amount", "Fines & bounties"),
    "PayBounties": ("Amount", "Fines & bounties"),
    "PayLegacyFines": ("Amount", "Fines & bounties"),
    "BuyExplorationData": ("Cost", "Data"),
    "BuyTradeData": ("Cost", "Data"),
    "Resurrect": ("Cost", "Rebuy"),
    "CrewHire": ("Cost", "Crew"),
    "PowerplayFastTrack": ("Cost", "Powerplay"),
    "CarrierBuy": ("Price", "Fleet carrier"),
    "BuySuit": ("Price", "On foot"),
    "BuyWeapon": ("Price", "On foot"),
    "UpgradeSuit": ("Cost", "On foot"),
    "UpgradeWeapon": ("Cost", "On foot"),
    "BuyMicroResources": ("Price", "On foot"),
    "NpcCrewPaidWage": ("Amount", "Crew wages"),
    "CrewHire": ("Cost", "Crew wages"),
    "BuyTradeData": ("Cost", "Market data"),
}


def _make_simple(field_name: str, category: str, sign: int, earning: bool):
    def handler(ctx, e):
        amt = _i(e.get(field_name))
        if field_name == "Price" and e["event"] == "BuyMicroResources" and e.get("TotalCost"):
            amt = _i(e.get("TotalCost"))
        if e["event"] == "Resurrect" and e.get("Bankrupt"):
            amt = 0
        add_ledger(ctx, e, category, sign * amt, _note(e))
        if earning:
            add_earning(ctx, e, category, amt)
    return handler


def _note(e: dict) -> str | None:
    for k in ("ShipType_Localised", "ShipType", "BuyItem_Localised", "SellItem_Localised",
              "Name_Localised", "Type_Localised"):
        if e.get(k):
            return str(e[k])
    return None


for _ev, (_f, _cat) in SIMPLE_INCOME.items():
    on(_ev)(_make_simple(_f, _cat, +1, True))
for _ev, (_f, _cat) in SIMPLE_INCOME_LEDGER_ONLY.items():
    on(_ev)(_make_simple(_f, _cat, +1, False))
for _ev, (_f, _cat) in SIMPLE_COSTS.items():
    on(_ev)(_make_simple(_f, _cat, -1, False))


@on("ShipyardBuy", "ModuleBuy")
def trade_in(ctx, e):
    # Buying a ship/module can also sell the old one in the same event.
    if e.get("SellPrice"):
        add_ledger(ctx, e, "Ships" if e["event"] == "ShipyardBuy" else "Outfitting",
                   _i(e.get("SellPrice")), "Sold old " + str(e.get("SellOldShip") or e.get("SellItem_Localised") or ""))


@on("CarrierBankTransfer")
def carrier_bank(ctx, e):
    if e.get("Deposit"):
        add_ledger(ctx, e, "Fleet carrier", -_i(e["Deposit"]), "Deposit to carrier")
    if e.get("Withdraw"):
        add_ledger(ctx, e, "Fleet carrier", _i(e["Withdraw"]), "Withdraw from carrier")
