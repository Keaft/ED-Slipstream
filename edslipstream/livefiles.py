"""The game rewrites a few small JSON files constantly (Status.json, Cargo.json, ...).
They describe *right now*, so we keep them in memory instead of the database and
re-read them whenever their modification time changes.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

WATCHED = ("Status.json", "Cargo.json", "NavRoute.json", "Market.json", "ModulesInfo.json",
           "Shipyard.json", "Outfitting.json", "ShipLocker.json")

# Status.json "Flags" bits (from Frontier's journal documentation)
FLAGS = {
    0: "Docked", 1: "Landed", 2: "Landing gear down", 3: "Shields up", 4: "Supercruise",
    5: "Flight assist off", 6: "Hardpoints deployed", 7: "In wing", 8: "Lights on",
    9: "Cargo scoop deployed", 10: "Silent running", 11: "Fuel scooping", 16: "Mass locked",
    17: "FSD charging", 18: "FSD cooldown", 19: "Fuel low", 20: "Overheating", 22: "In danger",
    23: "Being interdicted", 24: "In main ship", 25: "In fighter", 26: "In SRV", 27: "Analysis mode",
    28: "Night vision", 30: "FSD jump",
}


class LiveFiles:
    def __init__(self, journal_dir: Path | None):
        self.journal_dir = journal_dir
        self._mtimes: dict[str, float] = {}
        self.data: dict[str, dict] = {}
        self._lock = threading.Lock()

    def poll(self) -> bool:
        if not self.journal_dir:
            return False
        changed = False
        for name in WATCHED:
            p = self.journal_dir / name
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            if self._mtimes.get(name) == m:
                continue
            try:
                text = p.read_text(encoding="utf-8")
                obj = json.loads(text) if text.strip() else {}
            except (OSError, ValueError):
                continue        # caught it mid-write; try again next poll
            with self._lock:
                self._mtimes[name] = m
                self.data[name] = obj
            changed = True
        return changed

    def get(self, name: str) -> dict:
        with self._lock:
            return dict(self.data.get(name) or {})

    def status_summary(self) -> dict:
        s = self.get("Status.json")
        if not s:
            return {}
        flags = int(s.get("Flags", 0) or 0)
        return {
            "ts": s.get("timestamp"),
            "balance": s.get("Balance"),
            "cargo_tons": s.get("Cargo"),
            "flags": [label for bit, label in FLAGS.items() if flags & (1 << bit)],
            "destination": (s.get("Destination") or {}).get("Name_Localised") or (s.get("Destination") or {}).get("Name"),
            "legal_state": s.get("LegalState"),
            "fuel_main": (s.get("Fuel") or {}).get("FuelMain"),
            "fuel_reservoir": (s.get("Fuel") or {}).get("FuelReservoir"),
            "pips": s.get("Pips") if isinstance(s.get("Pips"), list) and len(s["Pips"]) == 3 else None,
        }
