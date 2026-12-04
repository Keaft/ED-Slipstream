"""Finds Elite's window on screen, so the overlay can sit on the same monitor as the game.

Only asks the desktop for window titles and positions (the same thing a taskbar does). It never touches the
game's process. X11 (Linux) and Windows are supported; elsewhere, or if anything goes wrong, it reports
"not found" and the overlay falls back to plain screen coordinates.
"""
from __future__ import annotations

import ctypes
import sys

TITLE = "Elite - Dangerous"          # the window is called "Elite - Dangerous (CLIENT)"
MIN_SIZE = 200


def find(title: str = TITLE, ref_hwnd: int | None = None) -> dict | None:
    """-> {"title", "x", "y", "w", "h", "states"} for the biggest matching window, or None.
    `ref_hwnd` (Windows): a window of ours; the game is measured in the same pixel units as that window (see _find_windows)."""
    try:
        if sys.platform.startswith("linux"):
            return _find_x11(title)
        if sys.platform.startswith("win"):
            return _find_windows(title, ref_hwnd)
    except Exception:
        return None
    return None


# ------------------------------------------------------------------ Windows
def _find_windows(title: str, ref_hwnd: int | None = None) -> dict | None:
    """The game's drawing area (not its title bar and borders) in the pixel units our own window uses.

    Windows lies to programs that are not DPI aware about positions on scaled screens, so the coordinates of another
    program's window only agree with ours when we measure them as the same kind of program: while looking, this thread
    takes on the DPI awareness of one of our own windows (`ref_hwnd`)."""
    user32 = ctypes.windll.user32
    found: list[dict] = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    class RECT(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    previous = None
    try:
        if ref_hwnd and hasattr(user32, "GetWindowDpiAwarenessContext"):
            user32.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
            user32.GetWindowDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            ctx = user32.GetWindowDpiAwarenessContext(ctypes.c_void_p(ref_hwnd))
            if ctx:
                previous = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(ctx))
    except Exception:
        previous = None

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if title.lower() in buf.value.lower():
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            x, y, w, h = r.l, r.t, r.r - r.l, r.b - r.t
            c, o = RECT(), POINT(0, 0)                                  # the drawing area: where the picture starts, below any title bar
            if user32.GetClientRect(hwnd, ctypes.byref(c)) and user32.ClientToScreen(hwnd, ctypes.byref(o)) \
                    and c.r - c.l >= MIN_SIZE and c.b - c.t >= MIN_SIZE:
                x, y, w, h = o.x, o.y, c.r - c.l, c.b - c.t
            if w >= MIN_SIZE and h >= MIN_SIZE and not user32.IsIconic(hwnd):
                found.append({"title": buf.value, "x": x, "y": y, "w": w, "h": h, "states": []})
        return True

    try:
        user32.EnumWindows(EnumProc(cb), 0)
    finally:
        if previous:
            try:
                user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(previous))
            except Exception:
                pass
    return max(found, key=lambda f: f["w"] * f["h"]) if found else None


# ------------------------------------------------------------------ X11
# Kept alive for the life of the process: Xlib keeps calling it, so it must never be garbage collected.
_HANDLER_T = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_HANDLER = _HANDLER_T(lambda d, e: 0)


def _find_x11(title: str) -> dict | None:
    from . import xlib
    x11 = xlib.load("X11")
    c_ulong, c_int, c_uint, c_void_p = ctypes.c_ulong, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p
    x11.XOpenDisplay.restype = c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XDefaultRootWindow.restype = c_ulong
    x11.XDefaultRootWindow.argtypes = [c_void_p]
    x11.XQueryTree.argtypes = [c_void_p, c_ulong, ctypes.POINTER(c_ulong), ctypes.POINTER(c_ulong),
                               ctypes.POINTER(ctypes.POINTER(c_ulong)), ctypes.POINTER(c_uint)]
    x11.XFetchName.argtypes = [c_void_p, c_ulong, ctypes.POINTER(ctypes.c_char_p)]
    x11.XFree.argtypes = [c_void_p]
    x11.XCloseDisplay.argtypes = [c_void_p]       # without this a 64-bit display pointer is cut to 32 bits and XCloseDisplay crashes
    x11.XFlush.argtypes = [c_void_p]
    x11.XGetGeometry.argtypes = [c_void_p, c_ulong, ctypes.POINTER(c_ulong), ctypes.POINTER(c_int), ctypes.POINTER(c_int),
                                 ctypes.POINTER(c_uint), ctypes.POINTER(c_uint), ctypes.POINTER(c_uint), ctypes.POINTER(c_uint)]
    x11.XTranslateCoordinates.argtypes = [c_void_p, c_ulong, c_ulong, c_int, c_int, ctypes.POINTER(c_int),
                                          ctypes.POINTER(c_int), ctypes.POINTER(c_ulong)]
    x11.XInternAtom.restype = c_ulong
    x11.XInternAtom.argtypes = [c_void_p, ctypes.c_char_p, c_int]
    x11.XGetAtomName.restype = ctypes.c_char_p
    x11.XGetAtomName.argtypes = [c_void_p, c_ulong]
    x11.XGetWindowProperty.argtypes = [c_void_p, c_ulong, c_ulong, ctypes.c_long, ctypes.c_long, c_int, c_ulong,
                                       ctypes.POINTER(c_ulong), ctypes.POINTER(c_int), ctypes.POINTER(c_ulong),
                                       ctypes.POINTER(c_ulong), ctypes.POINTER(c_void_p)]
    # A window that closes while we look would otherwise make Xlib kill the whole program.
    x11.XSetErrorHandler.argtypes = [_HANDLER_T]
    x11.XSetErrorHandler(_HANDLER)

    d = x11.XOpenDisplay(None)
    if not d:
        return None
    try:
        root = x11.XDefaultRootWindow(d)
        want = title.lower()
        hits = []

        def name_of(w) -> str:
            p = ctypes.c_char_p()
            if x11.XFetchName(d, w, ctypes.byref(p)) and p.value:
                text = p.value.decode("latin-1", "replace")
                x11.XFree(ctypes.cast(p, c_void_p))
                return text
            return ""

        def walk(w, depth):
            r, par, n = c_ulong(), c_ulong(), c_uint()
            kids = ctypes.POINTER(c_ulong)()
            if not x11.XQueryTree(d, w, ctypes.byref(r), ctypes.byref(par), ctypes.byref(kids), ctypes.byref(n)):
                return
            ids = [kids[i] for i in range(n.value)]
            if kids:
                x11.XFree(ctypes.cast(kids, c_void_p))
            for k in ids:
                nm = name_of(k)
                if want in nm.lower():
                    hits.append((k, nm))
                if depth < 3:
                    walk(k, depth + 1)

        walk(root, 0)
        best = None
        for w, nm in hits:
            rr, x, y, ww, hh, bw, dp = c_ulong(), c_int(), c_int(), c_uint(), c_uint(), c_uint(), c_uint()
            if not x11.XGetGeometry(d, w, ctypes.byref(rr), ctypes.byref(x), ctypes.byref(y), ctypes.byref(ww),
                                    ctypes.byref(hh), ctypes.byref(bw), ctypes.byref(dp)):
                continue
            if ww.value < MIN_SIZE or hh.value < MIN_SIZE:
                continue
            ax, ay, ch = c_int(), c_int(), c_ulong()
            x11.XTranslateCoordinates(d, w, root, 0, 0, ctypes.byref(ax), ctypes.byref(ay), ctypes.byref(ch))
            states = []
            at, fmt, nitems, after, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
            if x11.XGetWindowProperty(d, w, x11.XInternAtom(d, b"_NET_WM_STATE", 1), 0, 64, 0, 4, ctypes.byref(at),
                                      ctypes.byref(fmt), ctypes.byref(nitems), ctypes.byref(after), ctypes.byref(data)) == 0 and data.value:
                arr = ctypes.cast(data, ctypes.POINTER(c_ulong))
                for i in range(nitems.value):
                    s = x11.XGetAtomName(d, arr[i])
                    if s:
                        states.append(s.decode().replace("_NET_WM_STATE_", ""))
                x11.XFree(data)
            cand = {"title": nm, "x": ax.value, "y": ay.value, "w": ww.value, "h": hh.value, "states": states}
            if best is None or cand["w"] * cand["h"] > best["w"] * best["h"]:
                best = cand
        return best
    finally:
        x11.XCloseDisplay(d)


def main() -> int:
    """`python -m edslipstream.gamewindow` prints what find() sees as JSON. The overlay runs it as a separate
    short-lived process on Linux: Xlib's error handler is global to a process, and installing ours inside the
    overlay's own process would replace tkinter's and could crash it."""
    import json
    try:
        found = _find_x11(TITLE) if sys.platform.startswith("linux") else find()
    except Exception as e:             # say why on stderr: the overlay shows it in the log
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(json.dumps(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
