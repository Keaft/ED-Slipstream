"""Where things live on disk: the game's journal folder, and our own data folder.

The journal folder is detected automatically on Windows and on Linux (Steam/Proton).
If detection fails, run with --journal-dir "path" once and it is remembered.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

APP_NAME = "EDSlipstream"
ED_STEAM_APP_ID = "359320"
JOURNAL_SUBPATH = Path("Saved Games") / "Frontier Developments" / "Elite Dangerous"

DEFAULTS = {
    "journal_dir": None,
    "host": "127.0.0.1",
    "port": 8899,
    "open_browser": True,
    "eddn": True,           # listen to EDDN (receive-only) for market prices
}


LEGACY_NAME = "EDLogbook"        # the app's name before it became ED Slipstream; its data folder is moved over


def _folder(name: str) -> Path:
    if sys.platform.startswith("win"):
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / name
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / name
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / (name.lower())


def data_dir() -> Path:
    """Folder for our database and settings (not the game's folder).

    A folder left by the old name (ED Logbook) is renamed on first run, so nothing is lost."""
    d, old = _folder(APP_NAME), _folder(LEGACY_NAME)
    if not d.exists() and old.is_dir():
        try:
            old.rename(d)
        except OSError:
            pass
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return data_dir() / "config.json"


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    p = config_path()
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return cfg


def save_config(cfg: dict) -> None:
    config_path().write_text(json.dumps(cfg, indent=2), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Journal folder detection
# --------------------------------------------------------------------------- #

def _windows_saved_games() -> Path | None:
    """Ask Windows where 'Saved Games' is (it can be moved to another drive)."""
    try:
        import ctypes
        from ctypes import wintypes
        import uuid

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        u = uuid.UUID("{4C5C32FF-BB9D-43b0-B5B4-2D72E54EAAA4}")  # FOLDERID_SavedGames
        g = GUID()
        g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
        g.Data4[:] = u.bytes[8:]
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out)) == 0:
            path = Path(out.value)
            ctypes.windll.ole32.CoTaskMemFree(out)
            return path
    except Exception:
        pass
    return None


def _steam_roots() -> list[Path]:
    home = Path.home()
    roots = [
        home / ".steam" / "steam",
        home / ".steam" / "root",
        home / ".local" / "share" / "Steam",
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
        home / "snap" / "steam" / "common" / ".local" / "share" / "Steam",
    ]
    found: list[Path] = []
    for r in roots:
        if r.exists():
            found.append(r)
            # Extra Steam library folders (other drives) are listed here:
            vdf = r / "steamapps" / "libraryfolders.vdf"
            try:
                for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(errors="ignore")):
                    found.append(Path(m.group(1)))
            except OSError:
                pass
    # de-duplicate, keep order
    seen, out = set(), []
    for p in found:
        try:
            key = p.resolve()
        except OSError:
            key = p
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def candidate_journal_dirs() -> list[Path]:
    cands: list[Path] = []
    if sys.platform.startswith("win"):
        sg = _windows_saved_games()
        if sg:
            cands.append(sg / "Frontier Developments" / "Elite Dangerous")
        cands.append(Path.home() / JOURNAL_SUBPATH)
    else:
        for root in _steam_roots():
            cands.append(root / "steamapps" / "compatdata" / ED_STEAM_APP_ID / "pfx" /
                         "drive_c" / "users" / "steamuser" / JOURNAL_SUBPATH)
        # Lutris / Heroic / custom Wine prefixes commonly live here
        for prefix in (Path.home() / "Games", Path.home() / ".wine"):
            if prefix.exists():
                for p in prefix.glob("**/drive_c/users/*/Saved Games/Frontier Developments/Elite Dangerous"):
                    cands.append(p)
    return cands


def _has_journals(p: Path) -> bool:
    try:
        return p.is_dir() and any(p.glob("Journal.*.log"))
    except OSError:
        return False


def find_journal_dir(configured: str | None = None) -> Path | None:
    if configured:
        p = Path(configured).expanduser()
        return p if p.is_dir() else None
    best: Path | None = None
    best_mtime = -1.0
    for c in candidate_journal_dirs():
        if _has_journals(c):
            newest = max((f.stat().st_mtime for f in c.glob("Journal.*.log")), default=0)
            if newest > best_mtime:
                best, best_mtime = c, newest
    return best
