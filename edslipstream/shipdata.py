"""Turn a Loadout journal event into something a person can read, and into export links.

Modules arrive as internal names ("int_powerplant_size7_class5", "hpt_pulselaser_gimbal_medium").
Anything we don't recognise falls back to a tidied-up version of the internal name, so a new
module added by the game still shows up (just with a plainer label).
"""
from __future__ import annotations

import base64
import gzip
import html
import json
import re

RATINGS = "EDCBA"                      # class 1..5
HARDPOINT_SIZES = {"tiny": 0, "small": 1, "medium": 2, "large": 3, "huge": 4}

# --------------------------------------------------------------------------- names
INTERNAL = {
    "powerplant": "Power plant", "engine": "Thrusters", "hyperdrive": "Frame shift drive",
    "lifesupport": "Life support", "powerdistributor": "Power distributor", "sensors": "Sensors",
    "fueltank": "Fuel tank", "cargorack": "Cargo rack", "shieldgenerator": "Shield generator",
    "hullreinforcement": "Hull reinforcement", "modulereinforcement": "Module reinforcement",
    "fuelscoop": "Fuel scoop", "dockingcomputer": "Docking computer", "supercruiseassist": "Supercruise assist",
    "detailedsurfacescanner": "Detailed surface scanner", "repairer": "Auto field-maintenance unit",
    "refinery": "Refinery", "buggybay": "Planetary vehicle hangar", "fighterbay": "Fighter hangar",
    "fsdinterdictor": "FSD interdictor", "guardianfsdbooster": "Guardian FSD booster",
    "guardianhullreinforcement": "Guardian hull reinforcement",
    "guardianmodulereinforcement": "Guardian module reinforcement",
    "guardianshieldreinforcement": "Guardian shield reinforcement",
    "guardianpowerdistributor": "Guardian power distributor", "guardianpowerplant": "Guardian power plant",
    "dronecontrol": "Limpet controller", "passengercabin": "Passenger cabin", "metaalloyhullreinforcement": "Meta-alloy hull reinforcement",
    "corrosionproofcargorack": "Corrosion-resistant cargo rack", "stellarbodydiscoveryscanner": "Discovery scanner",
    "expmodulestabiliser": "Experimental module stabiliser", "planetapproachsuite": "Planetary approach suite",
    "multidronecontrol": "Multi-limpet controller", "colonisation": "Colonisation module",
    "xenoscanner": "Xeno scanner", "cargoscanner": "Cargo scanner",
}
WEAPONS = {
    "pulselaser": "Pulse laser", "pulselaserburst": "Burst laser", "beamlaser": "Beam laser",
    "railgun_burst": "Imperial hammer rail gun", "mining_abrblstr": "Abrasion blaster",
    "mining_seismchrgwarhd": "Seismic charge launcher", "mining_subsurfdispmisle": "Sub-surface displacement missile", "multicannon": "Multi-cannon", "cannon": "Cannon",
    "plasmaaccelerator": "Plasma accelerator", "railgun": "Rail gun", "slugshot": "Fragment cannon",
    "mininglaser": "Mining laser", "minelauncher": "Mine launcher", "flakmortar": "Remote release flak launcher",
    "dumbfiremissilerack": "Missile rack (dumbfire)", "basicmissilerack": "Missile rack (seeker)",
    "advancedtorppylon": "Torpedo pylon", "drunkmissilerack": "Pack-hound missile rack",
    "shockcannon": "Shock cannon", "plasmashockcannon": "Enhanced AX multi-cannon",
    "flechettelauncher": "Remote release flechette launcher", "causticmissile": "Enzyme missile rack",
    "pulsewavescanner": "Pulse wave analyser", "crimescanner": "Kill warrant scanner",
    "cloudscanner": "Frame shift wake scanner", "chafflauncher": "Chaff launcher",
    "heatsinklauncher": "Heat sink launcher", "electroniccountermeasure": "Electronic countermeasure",
    "plasmapointdefence": "Point defence", "shieldbooster": "Shield booster", "causticsinklauncher": "Caustic sink launcher",
    "cargoscanner": "Cargo scanner", "mrascanner": "Pulse wave analyser", "antiunknownshutdown": "Shutdown field neutraliser",
    "atmulticannon": "AX multi-cannon", "atdumbfiremissile": "AX missile rack", "xenonscanner": "Xeno scanner",
    "guardian_gausscannon": "Guardian gauss cannon", "guardian_plasmalauncher": "Guardian plasma charger",
    "guardian_shardcannon": "Guardian shard cannon", "gausscannon": "Gauss cannon",
    "cargoscanner_basic": "Cargo scanner", "mrascanner_basic": "Pulse wave analyser",
}
MOUNTS = {"fixed": "Fixed", "gimbal": "Gimballed", "turret": "Turreted"}

CORE_SLOTS = [("PowerPlant", "Power plant"), ("MainEngines", "Thrusters"), ("FrameShiftDrive", "Frame shift drive"),
              ("LifeSupport", "Life support"), ("PowerDistributor", "Power distributor"), ("Radar", "Sensors"),
              ("FuelTank", "Fuel tank")]
CORE_ORDER = {k: i for i, (k, _) in enumerate(CORE_SLOTS)}
COSMETIC = ("Decal", "Bobble", "PaintJob", "VesselVoice", "ShipCockpit", "WeaponColour", "EngineColour",
            "ShipName", "ShipID", "ShipKit", "Nameplate", "Spoiler", "Bumper", "Wings", "Tail")


def _title(token_string: str) -> str:
    s = token_string.replace("_", " ").strip()
    return s[:1].upper() + s[1:] if s else s


def describe(item: str) -> dict:
    """{"name", "size", "rating", "mount"} for an internal item name."""
    i = (item or "").lower()
    size = rating = mount = None
    m = re.search(r"size(\d+)", i)
    if m:
        size = int(m.group(1))
    m = re.search(r"class(\d+)", i)
    if m and 1 <= int(m.group(1)) <= 5:
        rating = RATINGS[int(m.group(1)) - 1]
    body = re.sub(r"^(hpt|int)_", "", i)
    for tok in body.split("_"):
        if tok in MOUNTS:
            mount = MOUNTS[tok]
        if tok in HARDPOINT_SIZES and i.startswith("hpt_"):
            size = HARDPOINT_SIZES[tok] if size is None else size
    drop = re.compile(r"size\d+|class\d+|fixed|gimbal|turret|tiny|small|medium|large|huge")
    core = "_".join(t for t in body.split("_") if not drop.fullmatch(t))
    name = None
    if i.startswith("hpt_"):
        for key in sorted(WEAPONS, key=len, reverse=True):
            if core == key or core.startswith(key + "_") or core.startswith(key):
                name = WEAPONS[key]
                break
    else:
        first = core.split("_")[0]
        for key in sorted(INTERNAL, key=len, reverse=True):
            if core.replace("_", "").startswith(key):
                name = INTERNAL[key]
                break
        if name == "Shield generator":
            if "strong" in body:
                name = "Prismatic shield generator"
            elif "fast" in body:
                name = "Bi-weave shield generator"
        if name == "Docking computer" and "advanced" in body:
            name = "Advanced docking computer"
        if name == "Docking computer" and "standard" in body:
            name = "Standard docking computer"
        if name == "Supercruise assist":
            name = "Supercruise assist"
    if not name and "armour" in i:
        grade = re.search(r"grade(\d+)", i)
        names = {"grade1": "Lightweight alloy", "grade2": "Reinforced alloy", "grade3": "Military grade composite",
                 "mirrored": "Mirrored surface composite", "reactive": "Reactive surface composite"}
        key = ("grade" + grade.group(1)) if grade else ("mirrored" if "mirrored" in i else "reactive" if "reactive" in i else "")
        name = names.get(key, "Armour")
        return {"name": name + " armour", "size": None, "rating": None, "mount": None}
    return {"name": name or _title(core or body), "size": size, "rating": rating, "mount": mount}


def _blueprint(eng: dict) -> dict:
    raw = eng.get("BlueprintName") or ""
    kind, _, rest = raw.partition("_")
    label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", rest or kind).replace("_", " ").strip()
    return {
        "engineer": eng.get("Engineer"), "blueprint": label.title() if label else raw, "kind": kind if rest else "",
        "level": eng.get("Level"), "quality": round(eng.get("Quality") or 0, 2),
        "experimental": eng.get("ExperimentalEffect_Localised") or _title(eng.get("ExperimentalEffect") or "").replace("Special ", ""),
        "modifiers": [{"label": _title(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", m.get("Label", ""))),
                       "value": m.get("Value"), "original": m.get("OriginalValue"), "less_is_good": bool(m.get("LessIsGood"))}
                      for m in eng.get("Modifiers", [])],
    }


def slot_group(slot: str) -> str | None:
    """hardpoints | utility | core | armour | optional | other, or None for cosmetic slots."""
    if re.fullmatch(r"(Small|Medium|Large|Huge)Hardpoint\d+", slot):
        return "hardpoints"
    if re.fullmatch(r"TinyHardpoint\d+", slot):
        return "utility"
    if slot in CORE_ORDER:
        return "core"
    if slot == "Armour":
        return "armour"
    if re.fullmatch(r"(Slot\d+_Size\d+|Military\d+)", slot):
        return "optional"
    if slot.startswith(COSMETIC):
        return None
    return "other"


# Ships that need a Large landing pad (journal names); everything else fits a Medium pad or smaller.
LARGE_PAD = {"anaconda", "belugaliner", "cutter", "empire_trader", "federation_corvette", "orca", "panthermkii",
             "type7", "type9", "type9_military"}


def pad_size(internal: str | None) -> str:
    """"L" if the ship needs a Large pad, else "M" (small and medium ships can use a Medium pad)."""
    return "L" if str(internal or "").lower() in LARGE_PAD else "M"


def is_real_ship(e: dict) -> bool:
    """Loadout events are also written for fighters and SRVs; those are not ships you own."""
    t = str(e.get("Ship") or "").lower()
    return not ("fighter" in t or "buggy" in t or t in ("srv", "testbuggy"))


def modules(loadout: dict) -> dict:
    groups: dict[str, list] = {k: [] for k in ("hardpoints", "utility", "core", "armour", "optional", "other")}
    for m in loadout.get("Modules") or []:
        slot = m.get("Slot") or ""
        g = slot_group(slot)
        if not g:
            continue
        d = describe(m.get("Item"))
        entry = {
            "slot": slot, "item": m.get("Item"), "on": bool(m.get("On", True)), "priority": m.get("Priority"),
            "health": m.get("Health"), "value": m.get("Value"), "ammo": m.get("AmmoInClip"),
            "hopper": m.get("AmmoInHopper"), "engineering": _blueprint(m["Engineering"]) if m.get("Engineering") else None,
            **d,
        }
        if g == "core":
            entry["label"] = dict(CORE_SLOTS)[slot]
        groups[g].append(entry)
    size_order = {"hardpoints": lambda e: (-(e["size"] or 0), e["slot"]), "utility": lambda e: e["slot"],
                  "core": lambda e: CORE_ORDER.get(e["slot"], 99), "armour": lambda e: e["slot"],
                  "optional": lambda e: (e["slot"].startswith("Military"), -(e["size"] or 0), e["slot"]),
                  "other": lambda e: e["slot"]}
    for k, rows in groups.items():
        rows.sort(key=size_order[k])
    return groups


# --------------------------------------------------------------------------- export
def loadout_json(raw: str) -> str:
    """The Loadout event exactly as the game wrote it (one JSON object), ready to paste into an import box."""
    return json.dumps(json.loads(raw), ensure_ascii=False, separators=(",", ":"))


def coriolis_url(raw: str) -> str:
    """The link EDMC's Coriolis plugin builds: the Loadout event, gzip-compressed, URL-safe base64."""
    data = json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(gzip.compress(data, mtime=0)).decode().replace("=", "%3D")
    return "https://coriolis.io/import?data=" + encoded


def edsy_post_page(raw: str, title: str) -> str:
    """A page that submits the loadout to EDSY's import endpoint (it takes a form POST, not a link)."""
    body = html.escape(loadout_json(raw), quote=True)
    t = html.escape(title)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Sending {t} to EDSY</title>
<style>body{{font:16px system-ui,sans-serif;background:#111110;color:#f0efec;display:grid;place-items:center;height:100vh;margin:0}}
button{{font:inherit;padding:8px 16px;border-radius:6px;border:1px solid #6b3a0d;background:#1c1c1a;color:inherit;cursor:pointer}}</style></head>
<body><form method="post" action="https://edsy.org/import" id="f">
<input type="hidden" name="import" value="{body}">
<p>Sending <strong>{t}</strong> to EDSY&hellip;</p>
<noscript><button type="submit">Open in EDSY</button></noscript>
<p style="color:#8d8c84;font-size:14px">Nothing happened? <button type="submit">Open in EDSY</button></p>
</form><script>document.getElementById('f').submit();</script></body></html>"""


def laden_range(jump_range, unladen_mass, fuel, cargo):
    """Jump range with the hold full. The journal's MaxJumpRange is for an empty hold; range falls in proportion
    to total mass, so scale it by (empty mass / loaded mass). Mass counts a full main tank, so this is an estimate
    that is slightly kind to a ship running low on fuel."""
    if not jump_range or not unladen_mass:
        return jump_range
    base = unladen_mass + (fuel or 0)
    return round(jump_range * base / (base + (cargo or 0)), 2)
