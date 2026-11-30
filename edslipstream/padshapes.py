"""Landing pad diagrams as plain drawing instructions, for the over-the-game overlay (tkinter canvas).

Same layout as web/pads.js (pad tables follow the EDMC LandingPad plugin by bgol). Every shape is a dict in a
`size` x `size` box: {"t": "poly"|"line"|"circle"|"rect", ...}. Colours are "#rrggbb".
"""
from __future__ import annotations

import math

SIN15, COS15 = math.sin(math.pi / 12), math.cos(math.pi / 12)
SHELLS = [1, 0.625, 0.455, 0.25]
GROUP = [(0, 0), (0, 0), (0, 2), (0, 2), (1, 0), (1, 0), (1, 1), (1, 2), (2, 0), (2, 2), (3, 0), (3, 0), (3, 1), (3, 2), (3, 2)]
STARPORTS = {"bernal", "coriolis", "orbis", "asteroidbase", "ocellus", "dodec"}
CARRIERS = {"fleetcarrier"}
GREY, DOT, MINE, GREEN, RED = "#7a7a72", "#5a5a54", "#ff8a1f", "#2fd12f", "#f27878"


def _sector_vec(s):
    a = s * math.pi / 6
    return -math.sin(a), math.cos(a)


def _pad_xy(pad, R, flipped):
    i = (pad - 1) % 45
    s, t = GROUP[i % 15]
    s += (i // 15) * 4
    if flipped:
        s = (s + 6) % 12
    dx, dy = _sector_vec(s)
    rt = R * COS15 * (SHELLS[t] + SHELLS[t + 1]) / 2
    return dx * rt, dy * rt, t


def _poly(r):
    return [(math.cos(math.radians(15 + 30 * k)) * r, math.sin(math.radians(15 + 30 * k)) * r) for k in range(12)]


def starport(pad: int, size: int = 200, flipped: bool = False) -> list[dict]:
    R, c = size / 2 - 6, size / 2
    out: list[dict] = []
    shells = [_poly(R * sc) for sc in SHELLS]
    for i, pts in enumerate(shells):
        out.append({"t": "poly", "pts": [(c + x, c + y) for x, y in pts], "outline": GREY, "w": 2 if i in (0, 3) else 1})
    for k, (x, y) in enumerate(shells[0]):
        x2, y2 = shells[3][k]
        out.append({"t": "line", "pts": [(c + x, c + y), (c + x2, c + y2)], "color": GREY, "w": 1})
    dy, dx = R * SHELLS[3], R * 0.75
    right, left = (RED, GREEN) if flipped else (GREEN, RED)
    out.append({"t": "line", "color": right, "w": 3,
                "pts": [(c, c - dy), (c + dx, c - dy), (c + R - 4, c - dy * .7), (c + R - 4, c + dy * .7), (c + dx, c + dy), (c, c + dy)]})
    out.append({"t": "line", "color": left, "w": 3,
                "pts": [(c, c - dy), (c - dx, c - dy), (c - R + 4, c - dy * .7), (c - R + 4, c + dy * .7), (c - dx, c + dy), (c, c + dy)]})
    dot = R * (SHELLS[0] - SHELLS[1]) / 4
    for p in range(1, 46):
        if p == pad:
            continue
        x, y, t = _pad_xy(p, R, flipped)
        r = dot * (3 - t) / (4 - t) * .55
        out.append({"t": "circle", "c": (c + x, c + y), "r": r, "fill": DOT})
    if 1 <= pad <= 45:
        x, y, t = _pad_xy(pad, R, flipped)
        r = dot * (3 - t) / (4 - t)
        out.append({"t": "circle", "c": (c + x, c + y), "r": r * 1.5, "outline": MINE, "w": 2})
        out.append({"t": "circle", "c": (c + x, c + y), "r": r * 1.1, "fill": MINE})
    return out


def _carrier_pads(squadron):
    lst = []
    for o in ([26, -26] if squadron else [0]):
        for y in (22, 2, -18, -38):
            for x in (-12, 2):
                lst.append((x + o, y, x + o + 10, y + 16))
        for x in (-22, 15):
            for y in (25, 10):
                lst.append((x + o, y, x + o + 7, y + 11))
        for x in ((-24, -18, 14, 20) if squadron else (-24, 14, 20, -18)):
            lst.append((x + o, 0, x + o + 4, 6))
    return lst


def carrier(pad: int, size: int = 200, flipped: bool = False, squadron: bool = False) -> list[dict]:
    w_units, h_units = (100 if squadron else 48), 76
    u = min((size - 8) / w_units, (size - 8) / h_units) * (-1 if flipped else 1)
    c = size / 2
    out = []
    for i, (x1, y1, x2, y2) in enumerate(_carrier_pads(squadron)):
        ax, bx = c + min(x1, x2) * u, c + max(x1, x2) * u
        ay, by = c + y1 * u, c + y2 * u
        mine = i + 1 == pad
        out.append({"t": "rect", "box": (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)),
                    "fill": MINE if mine else None, "outline": MINE if mine else GREY, "w": 2 if mine else 1})
    return out


def rotate(shapes: list[dict], size: float, deg: int) -> list[dict]:
    """The same picture turned clockwise by 0, 90, 180 or 270 degrees about its centre."""
    deg = int(deg) % 360
    if deg not in (90, 180, 270):
        return shapes
    c = size / 2

    def rp(p):
        x, y = p[0] - c, p[1] - c
        if deg == 90:
            x, y = -y, x
        elif deg == 180:
            x, y = -x, -y
        else:
            x, y = y, -x
        return (c + x, c + y)

    out = []
    for sh in shapes:
        n = dict(sh)
        if "pts" in n:
            n["pts"] = [rp(p) for p in n["pts"]]
        if "c" in n:
            n["c"] = rp(n["c"])
        if "box" in n:
            a, b = rp(n["box"][:2]), rp(n["box"][2:])
            n["box"] = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        out.append(n)
    return out


def for_station(station_type, pad, station_name="", size=200, flipped=False, rot=0):
    """Shapes for this station's pad diagram, or None (outposts, settlements: nothing to draw)."""
    try:
        pad = int(pad)
    except (TypeError, ValueError):
        return None
    t = (station_type or "").lower()
    if t in STARPORTS:
        return {"size": size, "shapes": rotate(starport(pad, size, flipped), size, rot)}
    if t in CARRIERS:
        return {"size": size, "shapes": rotate(carrier(pad, size, flipped, squadron=len(station_name or "") == 4), size, rot)}
    return None
