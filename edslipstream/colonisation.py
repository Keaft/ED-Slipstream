"""Colonisation: spotting the Raven Colonial EDMC plugin, and reading construction depots.

Raven Colonial (ravencolonial.com) is where commanders share a build, so ED Slipstream does not try to
sync anything itself. When its EDMC plugin is installed beside this one, the Colonisation tab appears,
links to it, and shows what your own journal knows about the system you have chosen.
"""
from __future__ import annotations

import re
from pathlib import Path

SITE = "https://ravencolonial.com"
_KEY = re.compile(r"raven[\W_]*colonial", re.I)


def find_raven(plugins_dir) -> dict:
    """Look through EDMC's plugins folder for the Raven Colonial plugin (any folder name that says raven colonial).
    EDMC switches a plugin off by adding '.disabled' to its folder name, so that is reported separately."""
    out = {"installed": False, "enabled": False, "folder": None, "checked": bool(plugins_dir)}
    if not plugins_dir:
        return out
    try:
        root = Path(plugins_dir)
        for d in sorted(root.iterdir()):
            if not d.is_dir():
                continue
            name = d.name
            disabled = name.endswith(".disabled")
            base = name[: -len(".disabled")] if disabled else name
            if _KEY.search(base) and ((d / "load.py").is_file() or disabled):
                out.update(installed=True, enabled=not disabled, folder=name)
                if not disabled:
                    break
    except OSError:
        pass
    return out


def tidy(name: str | None) -> str:
    """'$steel_name;' -> 'Steel' when there is no localised name."""
    n = re.sub(r"^\$|_name;$|;$", "", name or "")
    return n.replace("_", " ").title()
