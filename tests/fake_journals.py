"""Generates realistic-looking journal files for tests and UI previews."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


class JournalWriter:
    def __init__(self, folder: Path, start: datetime, cmdr: str, fid: str = "F1234567"):
        self.folder = folder
        self.t = start
        self.cmdr = cmdr
        self.fid = fid
        self.path = folder / f"Journal.{start.strftime('%Y-%m-%dT%H%M%S')}.01.log"
        self.fh = open(self.path, "a", encoding="utf-8")
        self.ev("Fileheader", part=1, language="English/UK", Odyssey=True, gameversion="4.0", build="r1")
        self.ev("Commander", FID=fid, Name=cmdr)

    def ev(self, event: str, dt: float = 5, **fields) -> dict:
        self.t += timedelta(seconds=dt)
        e = {"timestamp": self.t.strftime("%Y-%m-%dT%H:%M:%SZ"), "event": event, **fields}
        self.fh.write(json.dumps(e, separators=(",", ":")) + "\n")
        self.fh.flush()
        return e

    def close(self):
        self.fh.close()


def massacre(w: JournalWriter, mid: int, giver: str, target: str, kills: int, reward: int,
             system="Bibaridji", target_type="$MissionUtil_FactionTag_Pirate;"):
    return w.ev("MissionAccepted", Faction=giver, Name="Mission_MassacreWing",
                LocalisedName=f"Kill {target} faction Pirates", TargetType=target_type,
                TargetType_Localised="Pirates" if "Pirate" in target_type else "Civilians",
                TargetFaction=target, DestinationSystem=system, DestinationStation="Nobleport",
                Expiry=(w.t + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                Wing=True, Influence="++", Reputation="++", Reward=reward, KillCount=kills, MissionID=mid)


def bounty(w: JournalWriter, victim: str, reward=60000, dt=40):
    return w.ev("Bounty", dt=dt, Rewards=[{"Faction": "Local Security", "Reward": reward}],
                Target="krait_light", Target_Localised="Krait Phantom", TotalReward=reward,
                VictimFaction=victim)


def build_history(folder: Path, cmdr: str, fid: str, start: datetime, end: datetime,
                  credits: int = 2_000_000, seed: int = 7) -> int:
    """Months of play sessions with mixed activities. Returns the final balance."""
    import random
    rnd = random.Random(seed)
    bal = credits
    t = start
    ships = ["cobramkiii", "asp", "python", "krait_mkii", "anaconda", "federation_corvette"]
    prices = [350_000, 6_600_000, 56_000_000, 45_000_000, 146_000_000, 187_000_000]
    owned = 0
    while t < end - timedelta(hours=6):
        w = JournalWriter(folder, t, cmdr, fid=fid)
        w.ev("LoadGame", FID=fid, Commander=cmdr, Credits=bal, GameMode="Open", Ship=ships[owned], ShipID=owned)
        scale = min(12.0, max(1.0, bal / 20_000_000) ** 0.4)
        hours = rnd.uniform(1, 4)
        stop = w.t + timedelta(hours=hours)
        activity = rnd.choice(["bounty", "trade", "explore", "missions"])
        while w.t < stop:
            gap = rnd.uniform(60, 600)
            if activity == "bounty":
                r = int(rnd.uniform(20_000, 90_000) * scale)
                w.ev("Bounty", dt=gap, TotalReward=r, VictimFaction="Pirate Gang", Target="viper")
            elif activity == "trade":
                n = 32 * (owned + 1) * 4
                buy = int(rnd.uniform(800, 1500)); sell = buy + int(rnd.uniform(400, 2500) * scale ** 0.3)
                w.ev("MarketBuy", dt=gap, Type="gold", Type_Localised="Gold", Count=n, BuyPrice=buy, TotalCost=buy * n); bal -= buy * n
                w.ev("MarketSell", dt=gap, Type="gold", Type_Localised="Gold", Count=n, SellPrice=sell, TotalSale=sell * n, AvgPricePaid=buy); bal += sell * n
            elif activity == "explore":
                w.ev("FSDJump", dt=gap, StarSystem="Col 285 Sector " + str(rnd.randint(1, 999)))
            else:
                r = int(rnd.uniform(300_000, 2_500_000) * scale)
                w.ev("MissionCompleted", dt=gap * 2, Faction="Some Faction", Name="Mission_Delivery",
                     LocalisedName="Deliver goods", MissionID=rnd.randint(1, 10**9), Reward=r); bal += r
        if activity == "bounty":
            total = sum(json.loads(l)["TotalReward"] for l in open(w.path) if '"Bounty"' in l)
            w.ev("RedeemVoucher", Type="bounty", Amount=total); bal += total
        if activity == "explore":
            r = int(rnd.uniform(5_000_000, 40_000_000) * scale ** 0.5)
            w.ev("MultiSellExplorationData", TotalEarnings=r, BaseValue=r, Bonus=0, Discovered=[]); bal += r
        rep = int(rnd.uniform(5_000, 200_000) * scale); w.ev("RepairAll", Cost=rep); bal -= rep
        fuel = int(rnd.uniform(500, 6_000)); w.ev("RefuelAll", Cost=fuel, Amount=20); bal -= fuel
        if rnd.random() < 0.04:
            rebuy = int(prices[owned] * 0.05) + 100_000
            w.ev("Died", KillerName="Someone"); w.ev("Resurrect", Option="rebuy", Cost=rebuy, Bankrupt=False); bal -= rebuy
        if owned + 1 < len(ships) and bal > prices[owned + 1] * 1.6:
            owned += 1
            w.ev("ShipyardBuy", ShipType=ships[owned], ShipPrice=prices[owned], StoreOldShip=ships[owned - 1], StoreShipID=owned - 1)
            bal -= prices[owned]
            outfit = int(prices[owned] * 0.4)
            w.ev("ModuleBuy", Slot="Slot01", BuyItem="int_shieldgenerator", BuyItem_Localised="Shield Generator",
                 BuyPrice=outfit, Ship=ships[owned], ShipID=owned); bal -= outfit
        w.ev("Shutdown", dt=30)
        w.close()
        t = w.t + timedelta(hours=rnd.uniform(14, 70))
    return bal


def build_demo(folder: Path, now: datetime | None = None, history_days: int = 0) -> dict:
    """Two commanders; the second one is mid-way through a massacre stack, docked-ish."""
    folder.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    main_credits = 250_000_000
    if history_days:
        main_credits = build_history(folder, "Jameson", "F1234567", now - timedelta(days=history_days),
                                     now - timedelta(hours=2))

    # --- an older session for a second commander
    w = JournalWriter(folder, now - timedelta(days=3), "Alt Hauler", fid="F7654321")
    w.ev("LoadGame", FID="F7654321", Commander="Alt Hauler", Ship="Type9", Ship_Localised="Type-9 Heavy",
         ShipID=1, ShipName="Big Brick", ShipIdent="AH-01", Credits=12_000_000, GameMode="Solo")
    w.ev("Location", StarSystem="Sol", Docked=True, StationName="Galileo", StationType="Ocellus")
    w.ev("MarketBuy", Type="gold", Type_Localised="Gold", Count=500, BuyPrice=9000, TotalCost=4_500_000)
    w.ev("Undocked", StationName="Galileo")
    w.ev("FSDJump", dt=600, StarSystem="Alpha Centauri")
    w.ev("MarketSell", dt=60, Type="gold", Type_Localised="Gold", Count=500, SellPrice=11000,
         TotalSale=5_500_000, AvgPricePaid=9000)
    w.ev("Shutdown", dt=30)
    w.close()

    # --- main commander, an active session that started ~25 minutes ago
    w = JournalWriter(folder, now - timedelta(minutes=25), "Jameson")
    w.ev("LoadGame", FID="F1234567", Commander="Jameson", Ship="Krait_MkII", Ship_Localised="Krait Mk II",
         ShipID=7, ShipName="Night Shift", ShipIdent="JM-07", Credits=main_credits, GameMode="Open")
    w.ev("Location", StarSystem="Bibaridji", Docked=True, StationName="Nobleport", StationType="Coriolis")
    w.ev("Loadout", **sample_loadout())
    stored_ships_event(w)
    w.ev("Missions", Active=[], Failed=[], Complete=[])
    # stack: 3 givers vs one target faction
    massacre(w, 9001, "Bibaridji Gold Hand", "Pirates of Qi Yomi", 24, 12_500_000)
    massacre(w, 9002, "Bibaridji Gold Hand", "Pirates of Qi Yomi", 18, 11_000_000)
    massacre(w, 9003, "Nobleport Union", "Pirates of Qi Yomi", 30, 14_000_000)
    massacre(w, 9004, "Free Arcanonn", "Pirates of Qi Yomi", 20, 10_500_000)
    massacre(w, 9005, "Free Arcanonn", "Pirates of Qi Yomi", 12, 9_000_000,
             target_type="$MissionUtil_FactionTag_Civilian;")
    w.ev("MissionAccepted", Faction="Nobleport Union", Name="Mission_Delivery",
         LocalisedName="Deliver 20 units of Tea", Commodity="$Tea_Name;", Count=20,
         DestinationSystem="Qi Yomi", DestinationStation="Kelly Hub",
         Expiry=(w.t + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"), Reward=1_200_000, MissionID=9010)
    w.ev("Cargo", Vessel="Ship", Count=20, Inventory=[
        {"Name": "tea", "Name_Localised": "Tea", "MissionID": 9010, "Count": 20, "Stolen": 0}])
    w.ev("RefuelAll", Cost=1200, Amount=8)
    w.ev("BuyAmmo", Cost=45_000)
    w.ev("Undocked", StationName="Nobleport")
    w.ev("SupercruiseExit", dt=120, StarSystem="Bibaridji", Body="Bibaridji 5", BodyType="PlanetaryRing")
    for i in range(26):
        bounty(w, "Pirates of Qi Yomi", reward=55_000 + i * 1000)
    bounty(w, "Some Other Gang", reward=30_000)
    w.ev("FactionKillBond", dt=30, Reward=40_000, AwardingFaction="Nobleport Union", VictimFaction="Some Other Gang")
    w.ev("SupercruiseEntry", dt=60, StarSystem="Bibaridji")
    w.ev("DockingRequested", dt=30, StationName="Nobleport", StationType="Coriolis", MarketID=3222)
    w.ev("DockingGranted", dt=4, LandingPad=17, StationName="Nobleport", StationType="Coriolis", MarketID=3222)
    w.close()
    return {"folder": folder, "main": w}


def sample_loadout(ship="krait_mkii", ship_id=7, name="Night Shift", ident="JM-07") -> dict:
    """The fields of a realistic Loadout event (a combat Krait Mk II with some engineering)."""
    def mod(slot, item, **kw):
        return {"Slot": slot, "Item": item, "On": True, "Priority": 1, "Health": 1.0, "Value": 1_000_000, **kw}
    eng = {"Engineer": "Felicity Farseer", "EngineerID": 300100, "BlueprintID": 128673694,
           "BlueprintName": "FSD_LongRange", "Level": 5, "Quality": 1.0,
           "ExperimentalEffect": "special_fsd_heavy", "ExperimentalEffect_Localised": "Mass Manager",
           "Modifiers": [{"Label": "MaxFuelPerJump", "Value": 5.1, "OriginalValue": 4.5, "LessIsGood": 1},
                         {"Label": "FSDOptimalMass", "Value": 1850.0, "OriginalValue": 1500.0, "LessIsGood": 0}]}
    wep = {"Engineer": "Tod 'The Blaster' McQuinn", "EngineerID": 300260, "BlueprintID": 128673630,
           "BlueprintName": "Weapon_Overcharged", "Level": 5, "Quality": 0.8,
           "ExperimentalEffect": "special_incendiary_rounds", "ExperimentalEffect_Localised": "Incendiary Rounds",
           "Modifiers": [{"Label": "Damage", "Value": 21.0, "OriginalValue": 18.0, "LessIsGood": 0}]}
    return dict(
        Ship=ship, ShipID=ship_id, ShipName=name, ShipIdent=ident, HullValue=44_000_000, ModulesValue=180_000_000,
        HullHealth=1.0, UnladenMass=410.2, CargoCapacity=32, MaxJumpRange=21.37, Rebuy=11_200_000,
        FuelCapacity={"Main": 32.0, "Reserve": 0.63},
        Modules=[
            mod("HugeHardpoint1", "hpt_plasmaaccelerator_fixed_huge", Engineering=wep, AmmoInClip=5, AmmoInHopper=100),
            mod("LargeHardpoint1", "hpt_beamlaser_gimbal_large"),
            mod("MediumHardpoint1", "hpt_multicannon_turret_medium", AmmoInClip=100, AmmoInHopper=2100),
            mod("TinyHardpoint1", "hpt_heatsinklauncher_turret_tiny", AmmoInClip=1, AmmoInHopper=3),
            mod("TinyHardpoint2", "hpt_shieldbooster_size0_class5"),
            mod("Armour", "krait_mkii_armour_grade3"),
            mod("PowerPlant", "int_powerplant_size7_class5"),
            mod("MainEngines", "int_engine_size6_class5"),
            mod("FrameShiftDrive", "int_hyperdrive_size6_class5", Engineering=eng),
            mod("LifeSupport", "int_lifesupport_size4_class5"),
            mod("PowerDistributor", "int_powerdistributor_size7_class5"),
            mod("Radar", "int_sensors_size5_class5"),
            mod("FuelTank", "int_fueltank_size5_class3"),
            mod("Slot01_Size6", "int_shieldgenerator_size6_class5_strong"),
            mod("Slot02_Size5", "int_cargorack_size5_class1"),
            mod("Slot03_Size4", "int_dockingcomputer_advanced"),
            mod("PaintJob", "paintjob_krait_mkii_tactical_blue"),
            mod("ShipCockpit", "krait_mkii_cockpit"),
        ])


def stored_ships_event(w: JournalWriter, here_system="Bibaridji", here_station="Nobleport"):
    """A shipyard visit: two ships parked here, one in another system, one in transit."""
    return w.ev("StoredShips", StationName=here_station, MarketID=128000001, StarSystem=here_system,
                ShipsHere=[{"ShipID": 3, "ShipType": "python", "ShipType_Localised": "Python", "Name": "Old Faithful",
                            "Value": 71_000_000, "Hot": False},
                           {"ShipID": 5, "ShipType": "cobramkiii", "ShipType_Localised": "Cobra Mk III", "Name": "",
                            "Value": 380_000, "Hot": False}],
                ShipsRemote=[{"ShipID": 9, "ShipType": "type9", "ShipType_Localised": "Type-9 Heavy", "Name": "Hauler One",
                              "StarSystem": "Sol", "ShipMarketID": 128000002, "TransferPrice": 1_400_000,
                              "TransferTime": 3600, "Value": 79_000_000, "Hot": False},
                             {"ShipID": 11, "ShipType": "anaconda", "ShipType_Localised": "Anaconda", "Name": "Moving Day",
                              "InTransit": True, "Value": 140_000_000, "Hot": False}])
