"""Find X11 libraries even when the program's library path doesn't list them (NixOS, Flatpak, EDMC's own Python).

Tk already has libX11 loaded in the same process, so its full path can be read from /proc/self/maps; failing that we
look in the usual places, including the Nix store. A short-lived helper process gets the paths through environment variables.
"""
from __future__ import annotations

import ctypes
import glob
import os
import sys

NAMES = {"X11": "libX11.so.6", "Xext": "libXext.so.6"}


def _env(key: str) -> str:
    return "EDLB_LIB_" + key.upper()


def _from_maps(soname: str) -> str | None:
    try:
        with open("/proc/self/maps") as f:
            for line in f:
                p = line.split()[-1] if line.split() else ""
                if p.startswith("/") and os.path.basename(p).startswith(soname.rsplit(".so", 1)[0] + ".so"):
                    return p
    except OSError:
        pass
    return None


def _elf_matches(path: str) -> bool:
    """True when the file is a library of the same bit-size as this Python (the Nix store also holds 32-bit copies)."""
    try:
        with open(path, "rb") as f:
            head = f.read(5)
    except OSError:
        return False
    if head[:4] != b"\x7fELF":
        return True                    # not something we can judge: let ctypes decide
    return head[4] == (2 if sys.maxsize > 2**32 else 1)


def _search(soname: str) -> str | None:
    dirs = [d for d in os.environ.get("LD_LIBRARY_PATH", "").split(":") if d]
    dirs += ["/usr/lib", "/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu", "/lib64", "/usr/lib/aarch64-linux-gnu",
             "/run/current-system/sw/lib", "/run/opengl-driver/lib", "/app/lib", "/usr/local/lib"]
    for d in dirs:
        p = os.path.join(d, soname)
        if os.path.exists(p) and _elf_matches(p):
            return p
    for p in sorted(glob.glob("/nix/store/*/lib/" + soname)):
        if _elf_matches(p):
            return p
    return None


def find_path(key: str) -> str | None:
    soname = NAMES[key]
    return os.environ.get(_env(key)) or _from_maps(soname) or _search(soname)


def load(key: str):
    """ctypes handle for 'X11' or 'Xext'. Raises OSError with every place tried if it can't be found."""
    soname = NAMES[key]
    tried = []
    for cand in (os.environ.get(_env(key)), soname, _from_maps(soname), _search(soname)):
        if not cand:
            continue
        try:
            return ctypes.CDLL(cand)
        except OSError as e:
            tried.append(f"{cand}: {e}")
    raise OSError(f"{soname} not found ({'; '.join(tried) or 'no candidates'})")


def export_env(env: dict | None = None) -> dict:
    """Copy of `env` (default os.environ) carrying the library paths found in this process, for a child process."""
    out = dict(os.environ if env is None else env)
    for key in NAMES:
        p = find_path(key)
        if p:
            out[_env(key)] = p
    return out
