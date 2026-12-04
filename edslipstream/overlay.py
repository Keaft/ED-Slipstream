"""The in-game overlay: small borderless, always-on-top, see-through windows drawn over the game.

It is a completely separate program from the game. It never touches the game's process or memory and never
injects anything: it only asks ED Slipstream's own local server what to show, the same data you see in the web page.

Layout: the overlay is ONE window, the size of its frame (the outline you only see while you are arranging things). Everything it shows
is drawn on that one window: the widgets are put in groups, and each group is a block with its own place, size and see-through level
(the widgets inside a group share them). Moving a block only redraws; no window is created, moved or raised for it. A group without a
position of its own is stacked from the top of the frame. Only the blocks are visible and clickable: the rest of the frame is see-through
and lets the mouse through (Windows: a colour key; Linux/X11: a window shape; macOS: a transparent window).

Run by ED Slipstream itself when Settings > Overlay is set to "In the game" or "Both":
    python -m edslipstream.overlay --port 8899

Needs Python's tkinter. Works over Elite in *borderless* or *windowed* mode. A game in exclusive fullscreen
owns the screen and nothing can be drawn over it (any overlay has this limit, including Steam's own).
Under Wayland the desktop decides whether a window may stay on top: if it hides, run the game borderless
or use an X11 session.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

from . import gamewindow, xlib

_sink = None        # inside EDMarketConnector the plugin sends these lines to EDMC's log instead of stderr


def set_sink(fn) -> None:
    global _sink
    _sink = fn


def say(msg: str) -> None:
    """Diagnostics go to stderr (standalone: ED Slipstream shows them in its terminal as "overlay window: ..."
    lines) or to the plugin's log when set_sink() was called."""
    if _sink:
        _sink(msg)
    else:
        print(msg, file=sys.stderr, flush=True)


KEY = "#010203"                 # drawn as fully transparent on Windows
TONES = {"info": "#f0efec", "good": "#5fd38d", "warn": "#ffb02e", "bad": "#ff5c5c", "accent": "#ff8a1f"}
PANEL = "#101010"
BAR_FILL = {"info": "#2b4d6e", "good": "#1f6a38", "warn": "#7a560c", "bad": "#7a2020", "accent": "#7a4210"}
POLL_MS = 400          # how often we ask ED Slipstream what to show
FAST_MS = 120          # while a widget or the frame is being dragged
ARRANGE_MS = 300       # while arranging but not dragging
LOCAL_POS_SECONDS = 4.0  # trust a position we just dragged to until ED Slipstream reports it back
GIVE_UP_AFTER = 20              # polls with no answer from ED Slipstream before closing


def wrap(text: str, text_w, max_w: int) -> list[str]:
    """Break one line into several so none is wider than max_w pixels. The indent is kept (and added to follow-on lines)."""
    indent = len(text) - len(text.lstrip(" "))
    lead = " " * indent
    words, out, cur = text.strip().split(" "), [], ""
    for w in words:
        trial = (cur + " " + w) if cur else w
        if cur and text_w(lead + trial) > max_w:
            out.append(lead + cur)
            cur, lead = w, " " * (indent + 2)
        else:
            cur = trial
    out.append(lead + cur)
    return out


def _clip(text: str, width: int, text_w) -> str:
    """Cut text with an ellipsis so it fits `width` pixels."""
    if text_w(text) <= width:
        return text
    while text and text_w(text + "…") > width:
        text = text[:-1]
    return text.rstrip() + "…"


def layout(lines: list[dict], scale: float, text_w, diagram: dict | None = None, max_width: int = 340) -> tuple[int, int, list[tuple[int, str, str]]]:
    """Window size and where each line goes. `text_w` measures a string's width in pixels (tk supplies it).
    Lines wrap at `max_width` (before scaling) so the window grows downwards, not sideways. A pad diagram, if any, goes first."""
    pad, gap = round(10 * scale), round(4 * scale)
    line_h = round(20 * scale)
    dsize = round(diagram["size"] * scale) if diagram else 0
    limit = round(max_width * scale) - pad * 2
    gap_x = round(8 * scale)
    rows, colw = [], None            # rows: (text, colour) or (cells, colour, widths) for a column line
    for l in lines:
        colour = TONES.get(l.get("tone"), TONES["info"])
        if l.get("cols"):
            rows.append((l["cols"], colour, None, l))
            continue
        if l.get("kind") == "bar":
            rows.append((_clip(l["text"], limit, text_w), colour, None, l))
            continue
        for wl in wrap(l["text"], text_w, limit):
            rows.append((wl, colour, None, l))
    # column lines in a run share widths; a long first cell is cut with an ellipsis so the run fits the width
    i = 0
    while i < len(rows):
        if isinstance(rows[i][0], list):
            j = i
            while j < len(rows) and isinstance(rows[j][0], list):
                j += 1
            run = [r[0] for r in rows[i:j]]
            n = max(len(c) for c in run)
            ws = [max(text_w(c[k]) if k < len(c) else 0 for c in run) for k in range(n)]
            rest = sum(ws[1:]) + gap_x * (n - 1)
            ws[0] = min(ws[0], max(limit - rest, round(40 * scale)))
            for k in range(i, j):
                rows[k] = (rows[k][0], rows[k][1], ws, rows[k][3])
            i = j
        else:
            i += 1
    def total(r):
        return sum(r[2]) + gap_x * (len(r[2]) - 1) if r[2] else text_w(r[0])
    width = max([total(r) + (round(30 * scale) if r[3].get("kind") == "bar" else 0) for r in rows] + [round(120 * scale), dsize]) + pad * 2
    items, y = [], pad
    if diagram:
        y += dsize + (gap if rows else 0)
        if not rows:
            return width, dsize + pad * 2, items
    for cells, colour, ws, _ in rows:
        if ws is None and _.get("kind") == "bar":
            items.append((y, cells, colour, pad, _.get("frac") or 0.0, _.get("tone")))
        elif ws is None:
            items.append((y, cells, colour))
        else:
            x = pad
            for k, cell in enumerate(cells):
                cell = _clip(cell, ws[k], text_w) if k == 0 else cell
                dx = ws[k] - text_w(cell) if 0 < k < len(cells) - 1 else 0     # middle columns (numbers) line up on the right
                items.append((y, cell, colour, x + dx))
                x += ws[k] + gap_x
        y += line_h + gap
    return width, max(y - gap + pad, pad * 2 + line_h), items


# ---------------------------------------------------------------- click-through (so the game still gets your mouse)
def click_through(window, on: bool) -> None:
    try:
        _click_through(window, on)
        say(f"click-through {'on' if on else 'off'}")
    except Exception as e:
        say(f"click-through unavailable ({type(e).__name__}: {e}); the window will catch clicks over its own small area")


class _Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short), ("width", ctypes.c_ushort), ("height", ctypes.c_ushort)]


def _x11(window, work) -> int:
    """Run work(xext, display, win_id) for the window and the frames the window manager wrapped around it (they catch clicks and
    draw background too). Returns how many windows that was."""
    x11, xext = xlib.load("X11"), xlib.load("Xext")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    d = x11.XOpenDisplay(None)
    if not d:
        raise RuntimeError("could not open the X display (no DISPLAY?)")
    dp = ctypes.c_void_p(d)
    chain = [window.winfo_id()]
    try:
        x11.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                                   ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint)]
        x11.XFree.argtypes = [ctypes.c_void_p]
        for _ in range(6):
            root, parent, kids, n = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p(), ctypes.c_uint()
            if not x11.XQueryTree(dp, ctypes.c_ulong(chain[-1]), ctypes.byref(root), ctypes.byref(parent), ctypes.byref(kids), ctypes.byref(n)):
                break
            if kids.value:
                x11.XFree(kids)
            if not parent.value or parent.value == root.value:
                break
            chain.append(parent.value)
    except Exception as e:
        say(f"could not look up the window's frame ({type(e).__name__}: {e}); only the window itself is shaped")
    for w in chain:
        work(xext, dp, ctypes.c_ulong(w))
    x11.XFlush(dp)
    x11.XCloseDisplay(dp)
    return len(chain)


SHAPE_BOUNDING, SHAPE_INPUT, SHAPE_SET = 0, 2, 0


def shape_window(window, rects) -> None:
    """X11: only these rectangles (x, y, w, h) of the window are visible; None = the whole window again."""
    def work(xext, dp, win):
        if rects is None:
            xext.XShapeCombineMask(dp, win, SHAPE_BOUNDING, 0, 0, ctypes.c_ulong(0), SHAPE_SET)
        else:
            arr = (_Rect * max(1, len(rects)))(*[_Rect(int(x), int(y), max(1, int(w)), max(1, int(h))) for x, y, w, h in rects])
            xext.XShapeCombineRectangles(dp, win, SHAPE_BOUNDING, 0, 0, arr, len(rects), SHAPE_SET, 0)
    _x11(window, work)


def _click_through(window, on: bool) -> None:
    if True:
        if sys.platform.startswith("win"):
            hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
            GWL_EXSTYLE, LAYERED, TRANSPARENT, TOOL, NOACTIVATE = -20, 0x80000, 0x20, 0x80, 0x8000000
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE) | LAYERED | TOOL
            style = (style | TRANSPARENT | NOACTIVATE) if on else (style & ~TRANSPARENT & ~NOACTIVATE)
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        elif sys.platform.startswith("linux"):
            def work(xext, dp, win):
                if on:       # an empty input region: every click goes to the window underneath
                    xext.XShapeCombineRectangles(dp, win, SHAPE_INPUT, 0, 0, None, 0, SHAPE_SET, 0)
                else:        # no mask at all: normal input again
                    xext.XShapeCombineMask(dp, win, SHAPE_INPUT, 0, 0, ctypes.c_ulong(0), SHAPE_SET)
            say(f"click-through applied to {_x11(window, work)} window(s)")


GAP = 6                         # pixels between automatically stacked widgets


def place(frame: dict, items: list[dict]) -> dict:
    """Where each widget's window goes, relative to the frame's top-left corner.
    items: [{"id", "w", "h", "fx", "fy"}] in display order. A widget with fx/fy sits at that fraction of the room left in the frame
    (0 = against the left/top edge, 1 = against the right/bottom edge); the others are stacked from the top, in order."""
    out, y = {}, 0
    for it in items:
        if it.get("fx") is None or it.get("fy") is None:
            out[it["id"]] = (0, y)
            y += it["h"] + GAP
        else:
            out[it["id"]] = (round(max(0, frame["w"] - it["w"]) * it["fx"]), round(max(0, frame["h"] - it["h"]) * it["fy"]))
    return out


def fraction(frame: dict, size: tuple[int, int], rel: tuple[int, int]) -> tuple[float, float]:
    """The inverse of place() for a dragged widget: its top-left, relative to the frame, as fractions of the room around it."""
    fw, fh = max(0, frame["w"] - size[0]), max(0, frame["h"] - size[1])
    f = lambda v, room: round(min(1.0, max(0.0, v / room)), 3) if room else 0.0
    return f(rel[0], fw), f(rel[1], fh)




def dim(colour: str, f: float) -> str:
    """A colour at `f` of its strength (towards black): how a block that is less solid than the most solid one is drawn on the shared window."""
    if f >= 0.999 or not colour.startswith("#") or len(colour) != 7:
        return colour
    r, g, b = (int(colour[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % (round(r * f), round(g * f), round(b * f))


class Surface:
    """The one overlay window: as big as the frame, with everything drawn on a single canvas."""

    def __init__(self, owner):
        self.owner = owner
        tk = owner.tk
        self.root = tk.Toplevel(owner.root)
        r = self.root
        r.title("ED Slipstream overlay")
        self.style = None
        if owner.win:
            r.configure(bg=KEY)
            r.attributes("-transparentcolor", KEY)
        elif sys.platform == "darwin":
            r.attributes("-transparent", True)
            r.configure(bg="systemTransparent")
        bg = KEY if owner.win else "systemTransparent" if sys.platform == "darwin" else PANEL
        self.canvas = tk.Canvas(r, highlightthickness=0, bd=0, bg=bg)
        self.canvas.pack(fill="both", expand=True)
        for ev, fn in (("<ButtonPress-1>", self.press), ("<B1-Motion>", self.motion), ("<ButtonRelease-1>", self.release)):
            self.canvas.bind(ev, fn)
        r.report_callback_exception = lambda *a: say("error in the overlay window:\n" + "".join(traceback.format_exception(*a)))
        self.sig = None               # what is drawn on the canvas
        self.geom = None
        self.alpha = None
        self.shape = "unset"
        self.shape_ok = True
        self.through = None
        self.shown = False
        self.lifted = 0.0
        self.drag = None
        r.withdraw()

    def apply_style(self, style: str) -> None:
        """Windows and macOS: one kind of window. Linux: "normal" is a real always-on-top window with the
        no-frame "splash" hint, so the desktop keeps it above other windows; "unmanaged" bypasses the
        window manager completely (it then cannot raise it, but nothing can hide it either)."""
        if style == self.style:
            return
        r = self.root
        r.withdraw()
        if sys.platform.startswith("linux") and style in ("normal", "notification"):
            r.overrideredirect(False)
            try:
                r.attributes("-type", "notification" if style == "notification" else "splash")
            except Exception as e:
                say(f"could not set the window type ({e}); using an unmanaged window instead")
                r.overrideredirect(True)
        else:
            r.overrideredirect(True)
        try:
            r.attributes("-topmost", True)
        except Exception:
            pass
        self.style = style
        self.reset()

    def reset(self) -> None:
        """Forget what was told to the window system (a new window, or it was hidden): everything is sent again next time."""
        self.shown, self.sig, self.geom, self.alpha, self.through, self.shape = False, None, None, None, None, "unset"

    def place(self, x: int, y: int, w: int, h: int, alpha: float) -> None:
        """Put the window at x, y with this size. Only what changed is sent to the window system; the raise (to stay above a game that was
        raised after us) is repeated once a second."""
        r = self.root
        now = time.monotonic()
        g = (x, y, w, h)
        if g != self.geom:
            r.geometry(f"{w}x{h}+{x}+{y}")
            self.canvas.configure(width=w, height=h)
            self.geom = g
        if alpha != self.alpha and not self.owner.win:
            try:
                r.attributes("-alpha", float(alpha))
            except Exception:
                pass
            self.alpha = alpha
        if not self.shown:
            r.deiconify()
            r.attributes("-topmost", True)
            r.lift()
            self.win_topmost()
            self.lifted = now
        elif now - self.lifted > 1.0 and not self.owner.drag:
            r.attributes("-topmost", True)
            r.lift()
            self.win_topmost()
            self.lifted = now
        self.shown = True

    def win_topmost(self) -> None:
        """Windows: ask for "above everything, without taking focus" directly, which holds up better over a game than Tk's own flag."""
        if not self.owner.win:
            return
        try:
            u = ctypes.windll.user32
            u.GetParent.restype = ctypes.c_void_p
            u.GetParent.argtypes = [ctypes.c_void_p]
            u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            wid = self.root.winfo_id()
            hwnd = u.GetParent(wid) or wid
            u.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)   # NOSIZE | NOMOVE | NOACTIVATE | SHOWWINDOW
        except Exception:
            pass

    def hide(self) -> None:
        if self.shown:
            self.root.withdraw()
            self.shown = False

    def set_shape(self, rects) -> None:
        """Linux: show only the blocks; the rest of the frame is not there at all (so it cannot dim the game or catch clicks)."""
        if not sys.platform.startswith("linux") or not self.shape_ok:
            return
        key = None if rects is None else tuple(rects)
        if key == self.shape:
            return
        self.shape = key
        try:
            self.root.update_idletasks()
            shape_window(self.root, None if rects is None else list(rects))
        except Exception as e:
            self.shape_ok = False
            say(f"could not shape the window ({type(e).__name__}: {e}); the whole frame will be drawn as a dark rectangle: make the frame smaller")

    def set_click_through(self, want: bool) -> None:
        if self.through != want:
            self.root.update_idletasks()
            click_through(self.root, want)
            self.through = want

    # -- dragging (only while "Arrange" is on in Settings)
    def press(self, ev):
        self.owner.press(ev)

    def motion(self, ev):
        self.owner.motion(ev)

    def release(self, ev):
        self.owner.release(ev)


class Overlay:
    def __init__(self, port: int, tk_module=None, fetch=None, master=None):
        """`master`: inside EDMarketConnector, its Tk window. The overlay then becomes a Toplevel driven by EDMC's own
        event loop (no mainloop, no extra process) and `fetch` must return at once (EDMC's window is not allowed to block)."""
        if tk_module is None:
            import tkinter as tk_real
            from tkinter import font as tkfont
            self.tk, self.font_mod = tk_real, tkfont
        else:
            self.tk, self.font_mod = tk_module, tk_module.font
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.fetch = fetch or self._fetch
        self.threaded = master is not None      # inside EDMC nothing here may block its Tk thread
        self._box = {}
        self._busy = False
        self.misses = 0
        self.last = None
        self.root = self.tk.Toplevel(master) if master is not None else self.tk.Tk()      # hidden: owns the event loop; the surface hangs off it
        self.after_id = None
        self.closed = False
        self.win = sys.platform.startswith("win")
        self.root.title("ED Slipstream overlay")
        self.root.report_callback_exception = lambda *a: say("error in the overlay window:\n" + "".join(traceback.format_exception(*a)))
        try:
            r = self.root
            say(f"window created: python {sys.version.split()[0]}, tk {r.tk.call('info', 'patchlevel')}, platform {sys.platform}, "
                f"screen {r.winfo_screenwidth()}x{r.winfo_screenheight()}, DISPLAY={os.environ.get('DISPLAY')!r}, "
                f"WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY')!r}, session={os.environ.get('XDG_SESSION_TYPE')!r}")
        except Exception as e:
            say(f"window created (could not read details: {e})")
        self.root.withdraw()
        self.surface: Surface | None = None
        self.cards: dict[str, dict] = {}   # panel id -> its laid-out lines (cached until they change)
        self.screen_sent = False
        self.seen_redetect = None
        self.origin = (0, 0)
        self.frame_now = None          # the frame as last drawn: {"x","y","w","h"}
        self.local = {}                # things just dragged: ("frame",) or ("w", id) -> (value, time), shown at once until ED Slipstream reports them back
        self.verify_at = None
        self.force_unmanaged = False
        self.game, self.game_key, self.game_checked, self.probe = None, "unset", 0.0, None
        self.targets = {}              # panel id -> (settings section, key) a drag should update
        self.placed = {}               # panel id -> (x, y) inside the frame, as last drawn
        self.sizes = {}
        self.hit = []                  # [(id, x, y, w, h)] in drawing order, for clicks while arranging
        self.drag = None

    # ---------------------------------------------------------------- talking to ED Slipstream
    def _fetch(self):
        with urllib.request.urlopen(self.base + "/api/overlay", timeout=3) as resp:
            return json.loads(resp.read())

    def _post(self, body: dict) -> None:
        if self.threaded:
            threading.Thread(target=self._post_now, args=(body,), daemon=True).start()
        else:
            self._post_now(body)

    def _post_now(self, body: dict) -> None:
        req = urllib.request.Request(self.base + "/api/settings/overlay", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-EDLB": "1"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=3).read()
        except (urllib.error.URLError, OSError):
            pass

    def editing(self) -> bool:
        return bool(self.last and self.last.get("moving"))

    # ---------------------------------------------------------------- arranging: drag a block, move or resize the frame
    def _fresh(self, key, current):
        """A value we just dragged to wins until ED Slipstream reports it back (or a few seconds pass)."""
        v = self.local.get(key)
        if not v:
            return current
        value, t = v
        if value == current or time.monotonic() - t > LOCAL_POS_SECONDS:
            self.local.pop(key, None)
            return current
        return value

    def press(self, ev) -> None:
        if not self.editing() or not self.frame_now:
            return
        f = self.frame_now
        for pid, x, y, w, h in reversed(self.hit):                  # the block on top wins
            if x <= ev.x <= x + w and y <= ev.y <= y + h:
                if self.targets.get(pid, ("", ""))[1]:
                    self.drag = {"kind": "block", "id": pid, "dx": ev.x - x, "dy": ev.y - y}
                return
        if ev.x >= f["w"] - 28 and ev.y >= f["h"] - 28:
            self.drag = {"kind": "resize"}
        else:
            self.drag = {"kind": "frame", "dx": ev.x_root - self.surface.root.winfo_x(), "dy": ev.y_root - self.surface.root.winfo_y()}

    def motion(self, ev) -> None:
        d = self.drag
        if not d or not self.frame_now:
            return
        ox, oy = self.origin
        f = dict(self.frame_now)
        if d["kind"] == "resize":
            f["w"], f["h"] = max(160, ev.x), max(80, ev.y)
            self.local[("frame",)] = (f, time.monotonic())
        elif d["kind"] == "frame":
            f["x"], f["y"] = max(0, ev.x_root - d["dx"] - ox), max(0, ev.y_root - d["dy"] - oy)
            self.local[("frame",)] = (f, time.monotonic())
        else:
            size = self.sizes.get(d["id"], (0, 0))
            self.local[("w", d["id"])] = (fraction(f, size, (ev.x - d["dx"], ev.y - d["dy"])), time.monotonic())
        self.render()

    def release(self, ev) -> None:
        d, self.drag = self.drag, None
        if not d:
            return
        if d["kind"] in ("resize", "frame"):
            f = self.local.get(("frame",))
            if f:
                say(f"overlay frame set to +{f[0]['x']}+{f[0]['y']}, {f[0]['w']}x{f[0]['h']}, saving")
                self._post({"frame": dict(f[0])})
        else:
            v = self.local.get(("w", d["id"]))
            target, key = self.targets.get(d["id"], ("groups", ""))
            if v and key:
                say(f"{d['id']} placed at {v[0][0]:.2f}, {v[0][1]:.2f} of the frame, saving")
                self._post({target: {key: {"fx": v[0][0], "fy": v[0][1]}}})

    @staticmethod
    def place_of(pd: dict, cfg: dict) -> dict:
        """Where a block goes and how it looks: the server says so (it is the group's)."""
        return pd.get("place") or {}

    # ---------------------------------------------------------------- drawing
    def card(self, pd: dict, scale: float, max_w: int, edit: bool) -> dict:
        """The laid-out lines of one block, worked out again only when they changed."""
        lines, diagram = list(pd["lines"]), pd.get("diagram")
        sig = (tuple((l["text"], l.get("tone"), tuple(l.get("cols") or ()), l.get("frac")) for l in lines), scale, max_w,
               json.dumps(diagram, sort_keys=True) if diagram else None)
        c = self.cards.get(pd["id"])
        if c and c["sig"] == sig:
            return c
        f = self.font_mod.Font(family="TkDefaultFont", size=max(7, round(11 * scale)), weight="bold")
        w, h, items = layout(lines, scale, f.measure, diagram, max_w)
        c = {"sig": sig, "w": w, "h": h, "items": items, "diagram": diagram, "scale": scale, "font": f}
        self.cards[pd["id"]] = c
        return c

    def render(self) -> None:
        """Place the blocks inside the frame and draw them on the one window. The window itself is only touched when the frame
        moved or changed size; moving a block just redraws the canvas."""
        snap, sf = self.last, self.surface
        if not snap or not self.frame_now or not sf:
            return
        cfg, moving = snap["settings"], bool(snap.get("moving"))
        frame = self._fresh(("frame",), cfg.get("frame") or self.frame_now)
        self.frame_now = frame
        ox, oy = self.origin
        panels = [pd for pd in snap.get("panels", []) if pd["id"] in self.cards]
        items = []
        for pd in panels:
            wc = self.place_of(pd, cfg)
            fx, fy = wc.get("fx"), wc.get("fy")
            loc = self._fresh(("w", pd["id"]), (fx, fy) if fx is not None else None)
            if loc:
                fx, fy = loc
            c = self.cards[pd["id"]]
            self.sizes[pd["id"]] = (c["w"], c["h"])
            items.append({"id": pd["id"], "w": c["w"], "h": c["h"], "fx": fx, "fy": fy})
        self.placed = place(frame, items)
        ops = {pd["id"]: float(self.place_of(pd, cfg).get("opacity") or 0.85) for pd in panels}
        top = max(ops.values(), default=0.85)
        alpha = 1.0 if self.win else max(top, 0.45 if moving else 0)          # the window is as solid as its most solid block; the others are dimmed to match
        if moving:
            alpha = max(alpha, 0.9)
        self.hit = [(pd["id"], *self.placed[pd["id"]], *self.sizes[pd["id"]]) for pd in panels]
        sig = (frame["w"], frame["h"], moving, tuple((i, x, y, self.cards[i]["sig"], round(ops[i] / (alpha if not self.win else 1.0), 2))
                                                      for i, x, y, w, h in self.hit))
        if sig != sf.sig:
            sf.sig = sig
            self.paint(sf.canvas, frame, panels, ops, alpha, moving)
        sf.place(ox + frame["x"], oy + frame["y"], frame["w"], frame["h"], alpha)
        sf.set_shape(None if moving else [(x, y, min(w, frame["w"] - x), min(h, frame["h"] - y)) for _, x, y, w, h in self.hit])
        sf.set_click_through(not moving)

    def paint(self, c, frame: dict, panels: list, ops: dict, alpha: float, moving: bool) -> None:
        c.delete("all")
        if moving:
            w, h = frame["w"], frame["h"]
            c.create_rectangle(1, 1, w - 1, h - 1, fill="#1a1205", outline="#ff8a1f", width=2, dash=(6, 4))
            f = self.font_mod.Font(family="TkDefaultFont", size=10, weight="bold")
            c.create_text(10, 8, text=f"Overlay frame {w} × {h}: drag an empty part to move it, the corner to resize", fill="#ff8a1f", font=f, anchor="nw")
            c.create_polygon(w - 2, h - 22, w - 2, h - 2, w - 22, h - 2, fill="#ff8a1f", outline="")
        for pd in panels:
            card = self.cards[pd["id"]]
            x, y = self.placed[pd["id"]]
            w, h = card["w"], card["h"]
            k = 1.0 if self.win else ops[pd["id"]] / alpha
            if self.win:
                k = ops[pd["id"]]
            scale = card["scale"]
            c.create_rectangle(x, y, x + w, y + h, fill="#2a1d05" if moving else PANEL, outline="#ff8a1f" if moving else dim("#3a3a38", k), width=2 if moving else 1)
            if card["diagram"]:
                self.draw_diagram(c, card["diagram"], scale, w, x, y, k)
            for it in card["items"]:
                if len(it) > 5:                                      # a progress bar: track, filled part, then the words on top
                    bx, bw, bh = x + it[3], w - 2 * it[3], round(20 * scale)
                    c.create_rectangle(bx, y + it[0], bx + bw, y + it[0] + bh, fill=dim("#1d1d1b", k), outline=dim("#3a3a38", k))
                    if it[4] > 0:
                        c.create_rectangle(bx, y + it[0], bx + round(bw * it[4]), y + it[0] + bh, fill=dim(BAR_FILL.get(it[5], BAR_FILL["info"]), k), outline="")
                    c.create_text(bx + round(6 * scale), y + it[0] + bh // 2, text=it[1], fill=dim(it[2], k), font=card["font"], anchor="w")
                    continue
                c.create_text(x + (it[3] if len(it) > 3 else round(10 * scale)), y + it[0], text=it[1], fill=dim(it[2], k), font=card["font"], anchor="nw")

    # ---------------------------------------------------------------- following the game window
    def _note_game(self, g) -> None:
        key = None if g is None else (g["x"], g["y"], g["w"], g["h"])
        if key != self.game_key:
            self.game_key = key
            if g:
                say(f"game window found: {g['title']!r} at +{g['x']}+{g['y']}, {g['w']}x{g['h']}, state {g['states'] or 'normal'}; "
                    f"the overlay is placed relative to its top-left corner")
            else:
                say("game window not found (looking for a window titled 'Elite - Dangerous'); using screen coordinates")
        self.game = g

    def game_origin(self, cfg) -> tuple[int, int]:
        """Where the game window's top-left corner is (0, 0 when not following it or it can't be found).
        Looked up every few seconds, and what was found is reported in the terminal whenever it changes."""
        if cfg.get("anchor", "game") != "game":
            return 0, 0
        now = time.monotonic()
        if sys.platform.startswith("linux"):
            # A separate short-lived process (see gamewindow.main): never touch Xlib's global error handler in here.
            if self.probe is not None and self.probe.poll() is not None:
                out = ""
                try:
                    out = self.probe.stdout.read()
                except (OSError, ValueError):
                    pass
                err = ""
                try:
                    err = self.probe.stderr.read().strip().splitlines()[-1]
                except (OSError, ValueError, IndexError, AttributeError):
                    pass
                code, self.probe = self.probe.returncode, None
                if code != 0:
                    if self.game_key != "probe-failed":
                        say(f"looking for the game window failed (exit code {code}{': ' + err if err else ''}); using screen coordinates")
                        self.game_key = "probe-failed"
                    self.game = None
                else:
                    try:
                        self._note_game(json.loads(out))
                    except ValueError:
                        self._note_game(None)
            if self.probe is None and now - self.game_checked > 4:
                self.game_checked = now
                try:
                    pkg_parent = str(Path(__file__).resolve().parent.parent)
                    env = xlib.export_env()
                    env["PYTHONPATH"] = pkg_parent + os.pathsep + os.environ.get("PYTHONPATH", "")
                    self.probe = subprocess.Popen([sys.executable, "-m", "edslipstream.gamewindow"], stdout=subprocess.PIPE,
                                                  stderr=subprocess.PIPE, text=True, env=env)
                except OSError:
                    self.probe = None
        elif now - self.game_checked > 3:
            self.game_checked = now
            try:
                ref = self.surface.root.winfo_id() if self.win else None
            except Exception:
                ref = None
            self._note_game(gamewindow.find(ref_hwnd=ref))
        return (self.game["x"], self.game["y"]) if self.game else (0, 0)

    # ---------------------------------------------------------------- drawing
    def draw_diagram(self, c, diagram: dict, scale: float, width: int, dx: int = 0, dy: int = 0, k_dim: float = 1.0) -> None:
        """The landing pad picture, centred at the top of the window."""
        k = scale
        ox = dx + (width - diagram["size"] * k) / 2
        oy = dy + round(10 * k)

        def pt(p):
            return (ox + p[0] * k, oy + p[1] * k)

        for sh in diagram["shapes"]:
            w = max(1, round(sh.get("w", 1) * k))
            t = sh["t"]
            if t == "poly":
                pts = [v for p in sh["pts"] for v in pt(p)]
                c.create_polygon(*pts, fill="", outline=dim(sh["outline"], k_dim), width=w)
            elif t == "line":
                pts = [v for p in sh["pts"] for v in pt(p)]
                c.create_line(*pts, fill=dim(sh["color"], k_dim), width=w)
            elif t == "circle":
                cx, cy = pt(sh["c"]); r = sh["r"] * k
                c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=dim(sh.get("fill") or "", k_dim) if sh.get("fill") else "", outline=dim(sh.get("outline") or "", k_dim) if sh.get("outline") else "", width=w if sh.get("outline") else 0)
            elif t == "rect":
                x1, y1 = pt(sh["box"][:2]); x2, y2 = pt(sh["box"][2:])
                c.create_rectangle(x1, y1, x2, y2, fill=dim(sh.get("fill") or "", k_dim) if sh.get("fill") else "", outline=dim(sh["outline"], k_dim), width=w)

    def hide_all(self, why: str) -> None:
        sf = self.surface
        if (sf and sf.shown) or self.verify_at is not None or getattr(self, "_hidden_why", None) != why:
            say("hidden: " + why)
        self._hidden_why = why
        if sf:
            sf.hide()

    def draw(self, snap: dict) -> None:
        cfg, moving = snap["settings"], bool(snap.get("moving"))
        panels = snap.get("panels")
        if panels is None:                         # an older ED Slipstream: one block of lines
            panels = [{"id": "main", "label": "", "lines": snap.get("lines", []), "diagram": snap.get("diagram")}] if (snap.get("lines") or snap.get("diagram")) else []
        if cfg["mode"] not in ("game", "both"):
            return self.hide_all(f"mode is {cfg['mode']!r}")
        if not panels and not moving:
            return self.hide_all("nothing to show right now")
        self._hidden_why = None
        if self.surface is None:
            self.surface = Surface(self)
        style = "unmanaged" if self.force_unmanaged else cfg.get("style", "normal")
        self.surface.apply_style(style)
        ox, oy = self.game_origin(cfg)
        self.origin = (ox, oy)
        frame = self._fresh(("frame",), cfg.get("frame") or {"x": cfg.get("x", 40), "y": cfg.get("y", 120), "w": 360, "h": 520})
        self.frame_now = frame
        self.targets = {pd["id"]: (pd.get("target", "groups"), pd.get("key", "")) for pd in panels}
        for pid in list(self.cards):
            if pid not in self.targets:
                del self.cards[pid]
        for pd in panels:
            scale = float((self.place_of(pd, cfg).get("scale")) or 1)
            self.card(pd, scale, max(80, int(frame["w"] / scale)), moving)      # lines wrap at the frame's width, whatever the block's size
        was_shown = self.surface.shown
        self.render()
        first = self.surface
        if not was_shown or self.verify_at is None and not getattr(self, "_verified", False):
            if self.verify_at is None and not getattr(self, "_verified", False):
                self.verify_at = time.monotonic() + 1.2
                first.root.update_idletasks()
                say(f"shown: {len(panels)} block(s) on one {frame['w']}x{frame['h']} window at +{ox + frame['x']}+{oy + frame['y']}")
                self._verify_target = (first, ox + frame["x"], oy + frame["y"])
        if self.verify_at and time.monotonic() >= self.verify_at and not self.drag:
            self.verify_at = None
            self._verified = True
            self.verify_placement(*self._verify_target)

    def redetect(self) -> None:
        """Look for the game window again right now and redo the window setup (the Re-detect button in Settings)."""
        say("re-detecting: looking for the game window again and re-applying the window style")
        self.game_checked, self.game_key, self.game = 0.0, "unset", None
        if self.probe is not None:
            try:
                self.probe.kill()
            except Exception:
                pass
            self.probe = None
        if self.surface:
            self.surface.style = None
            self.surface.reset()
        self.verify_at, self._verified = None, False
        self.force_unmanaged = False

    def verify_placement(self, panel: Surface, want_x: int, want_y: int) -> None:
        """A window manager may move a window after we place it. Say so, and take the window manager out of it."""
        try:
            panel.root.update_idletasks()
            gx, gy = panel.root.winfo_rootx(), panel.root.winfo_rooty()
        except Exception:
            return
        if abs(gx - want_x) <= 4 and abs(gy - want_y) <= 4:
            say(f"placement checked: the window is where we put it (+{gx}+{gy})")
            return
        say(f"the window manager moved the window: wanted +{want_x}+{want_y} but it is at +{gx}+{gy}")
        if sys.platform.startswith("linux") and not self.force_unmanaged:
            say("switching to an unmanaged window (the window manager can no longer move it)")
            self.force_unmanaged = True
            if self.surface:
                self.surface.style = None
                self.surface.reset()
            self._verified = False

    def _fetch_bg(self) -> None:
        try:
            self._box = {"snap": self.fetch()}
        except Exception as e:
            self._box = {"err": e}
        self._busy = False

    def _get(self):
        """The newest snapshot. Threaded: start a fetch in the background and use the last answer."""
        if not self.threaded:
            return self.fetch()
        if not self._busy:
            self._busy = True
            threading.Thread(target=self._fetch_bg, daemon=True).start()
        box = self._box
        if "err" in box:
            raise box["err"] if isinstance(box["err"], (OSError, ValueError, KeyError)) else OSError(str(box["err"]))
        if "snap" not in box:
            return self.last or {"settings": {"mode": "off"}, "lines": [], "_pending": True}
        return box["snap"]

    def tick(self) -> None:
        try:
            snap = self._get()
            if snap.get("_pending"):
                if not self.closed:
                    self.after_id = self.root.after(300, self.tick)
                return
            if not self.screen_sent:
                self.screen_sent = True
                self._post({"screen": [self.root.winfo_screenwidth(), self.root.winfo_screenheight()]})
            if self.last is None:
                say(f"connected to ED Slipstream at {self.base}; mode {snap['settings']['mode']!r}")
            self.misses = 0
            self.last = snap
            rd = snap.get("redetect")
            if self.seen_redetect is None:
                self.seen_redetect = rd
            elif rd != self.seen_redetect:
                self.seen_redetect = rd
                self.redetect()
            if not self.drag:
                self.draw(snap)
        except (urllib.error.URLError, OSError, ValueError, KeyError):
            self.misses += 1
            if self.misses in (1, GIVE_UP_AFTER):
                say(f"cannot reach ED Slipstream at {self.base} (attempt {self.misses}/{GIVE_UP_AFTER})")
            if self.misses >= GIVE_UP_AFTER:
                self.close()
                return
        if not self.closed:
            dragging = bool(self.drag or self.local)
            self.after_id = self.root.after(FAST_MS if dragging else ARRANGE_MS if (self.last or {}).get("moving") else POLL_MS, self.tick)

    def close(self) -> None:
        self.closed = True
        try:
            if self.after_id is not None:
                self.root.after_cancel(self.after_id)
            self.root.destroy()
        except Exception:
            pass

    def start(self) -> None:
        """Begin polling (inside EDMC: its event loop runs us)."""
        self.after_id = self.root.after(200, self.tick)

    def run(self) -> None:
        self.start()
        self.root.mainloop()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8899)
    args = ap.parse_args(argv)
    say("starting")
    if sys.platform.startswith("win"):
        try:                               # before any window exists: see real pixels on a scaled screen, so the game window and ours agree
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    try:
        Overlay(args.port).run()
    except ImportError:
        say("tkinter is not installed for this Python, so the in-game overlay cannot open.")
        return 2
    except Exception as e:      # e.g. tkinter.TclError: no display
        say(f"could not open the overlay window: {type(e).__name__}: {e}")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
