"""ED Slipstream as an EDMarketConnector (EDMC) plugin.

Put this folder in EDMC's plugins folder (File > Settings > Plugins > Open) and restart EDMC.
EDMC reads the journal and talks to Inara / EDSM / EDDN / Frontier; this plugin runs the ED Slipstream dashboard
beside it and takes fleet carrier readings from EDMC's Frontier access.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import webbrowser
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

plugin_name = PLUGIN_DIR.name
try:
    from config import appname, appversion          # EDMC
    logger = logging.getLogger(f"{appname}.{plugin_name}")
except Exception:                                    # running outside EDMC (tests)
    appname, appversion = "EDMarketConnector", None
    logger = logging.getLogger(plugin_name)
if not logger.hasHandlers():                         # EDMC normally sets this up; be safe
    logger.setLevel(logging.INFO)

_core = None
_cmdr = None
_label = None
_parent = None
_overlay = None
_status = "starting"
_stop = threading.Event()


def _edmc_config():
    try:
        from config import config
        return config
    except Exception:
        return None


def _journal_dir(cfg_dir):
    from edslipstream import config as elcfg
    ec = _edmc_config()
    for getter in ("get_str",):
        try:
            d = getattr(ec, getter)("journaldir") if ec else None
            if d:
                p = Path(d).expanduser()
                if p.is_dir():
                    return p
        except Exception:
            pass
    try:
        d = getattr(ec, "default_journal_dir_path", None) if ec else None
        if d is None and ec is not None:
            d = getattr(ec, "default_journal_dir", None)
        if d and Path(d).is_dir():
            return Path(d)
    except Exception:
        pass
    return elcfg.find_journal_dir(cfg_dir)


def url() -> str | None:
    return _core.url if _core else None


def plugin_start3(plugin_dir: str) -> str:
    """EDMC calls this once at startup, on its main thread. Returns the name shown in its Plugins tab."""
    global _core, _status
    try:
        from edslipstream import __version__, config as elcfg, overlay
        from edslipstream.core import Core
        overlay.set_sink(lambda m: logger.info("overlay: %s", m))
        cfg = elcfg.load_config()
        cfg["host"] = "127.0.0.1"
        jd = _journal_dir(cfg.get("journal_dir"))
        if not jd:
            logger.warning("could not find the journal folder")
        _core = Core(jd, elcfg.data_dir() / "logbook.sqlite", cfg, "plugin")
        _core.app.edmc = {"version": str(appversion() if callable(appversion) else appversion or "")}
        _core.app.plugins_dir = str(PLUGIN_DIR.parent)
        _core.app.quit_with_browser = False
        _core.start(serve_in_thread=True)
        _status = "running"
        _stop.clear()
        logger.info("ED Slipstream %s running at %s", __version__, _core.url)
    except OSError as e:
        _status = f"could not start: {e}"
        _core = None
        logger.error("could not start the web server (is another ED Slipstream running on that port?): %s", e)
    except Exception:
        _status = "failed to start (see EDMC log)"
        _core = None
        logger.exception("ED Slipstream failed to start")
    return "ED Slipstream"


def plugin_stop() -> None:
    global _core, _overlay
    _stop.set()
    if _overlay:
        try:
            _overlay.close()
        except Exception:
            pass
        _overlay = None
    if _core:
        try:
            _core.stop()
        except Exception:
            logger.exception("error while stopping")
        _core = None


def open_dashboard(*_a) -> None:
    if _core:
        webbrowser.open(_core.url)


def plugin_app(parent):
    """A small line in EDMC's main window: click to open the dashboard. Also drives the in-game overlay."""
    global _label, _parent
    import tkinter as tk
    _parent = parent
    _label = tk.Label(parent, text="ED Slipstream: " + (_core.url if _core else _status), cursor="hand2", fg="blue",
                      font=("TkDefaultFont", 9, "underline"))
    _label.bind("<Button-1>", open_dashboard)
    parent.after(1500, _overlay_tick)
    return _label


class _Alive:
    """Stands in for the overlay's child process in the settings snapshot."""
    def __init__(self, overlay):
        self.o = overlay

    def poll(self):
        return None if not self.o.closed else 0


def _overlay_tick() -> None:
    """Start/stop the over-the-game window as Settings asks (runs on EDMC's Tk thread)."""
    global _overlay
    parent = _parent
    if parent is None:
        return
    try:
        if _core:
            st = _core.overlay_state
            want = st.cfg["mode"] in ("game", "both")
            if _overlay is not None and _overlay.closed:
                _overlay = st.proc = None
            if want and _overlay is None:
                from edslipstream import overlay
                from edslipstream.overlaystate import tk_available
                ok, why = tk_available()
                if ok:
                    _overlay = overlay.Overlay(int(_core.cfg["port"]), master=parent.winfo_toplevel())
                    st.proc, st.error = _Alive(_overlay), None
                    _overlay.start()
                else:
                    st.error = why
            elif not want and _overlay is not None:
                _overlay.close()
                _overlay = st.proc = None
    except Exception:
        logger.exception("overlay")
    try:
        parent.after(1500, _overlay_tick)
    except Exception:
        pass


def journal_entry(cmdr, is_beta, system, station, entry, state):
    """EDMC calls this for every journal line. Must be quick: we only remember the commander and nudge our reader."""
    global _cmdr
    _cmdr = cmdr or _cmdr
    if _core is not None:
        _core.ingestor.poke()


def capi_fleetcarrier(data) -> None:
    """EDMC calls this with Frontier's /fleetcarrier answer (about every 15 minutes while you play, if you own a carrier)."""
    if _core is None:
        return
    try:
        from edslipstream import capi
        cmdr = _cmdr or _core.ingestor.progress.current_cmdr
        if cmdr and capi.ingest(_core.database, _core.ingestor.lock, cmdr, getattr(data, "data", data)):
            logger.info("stored a fleet carrier reading for %s", cmdr)
    except Exception:
        logger.exception("could not store the fleet carrier reading")
