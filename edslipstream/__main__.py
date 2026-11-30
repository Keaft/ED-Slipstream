"""Start ED Slipstream:  python -m edslipstream   (see README for options)"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__, config
from .core import Core
from .overlaystate import tk_available

log = logging.getLogger("edslipstream")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="edslipstream", description="Elite Dangerous companion dashboard")
    ap.add_argument("--journal-dir", help="folder containing Journal.*.log (remembered for next time)")
    ap.add_argument("--port", type=int, help="web port (default 8899)")
    ap.add_argument("--host", help="127.0.0.1 = this PC only (default); 0.0.0.0 = allow phones/tablets on your network")
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    ap.add_argument("--keep-running", action="store_true",
                    help="don't quit when the last browser tab is closed (default: quit)")
    ap.add_argument("--rebuild", action="store_true", help="re-read all journals from scratch")
    ap.add_argument("--db", help="database file (default: in your user data folder)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    log = logging.getLogger("edslipstream")

    cfg = config.load_config()
    if args.journal_dir:
        cfg["journal_dir"] = str(Path(args.journal_dir).expanduser())
    for key in ("port", "host"):
        if getattr(args, key):
            cfg[key] = getattr(args, key)
    config.save_config(cfg)

    journal_dir = config.find_journal_dir(cfg.get("journal_dir"))
    if journal_dir:
        log.info("Journals: %s", journal_dir)
    else:
        log.warning("Could not find your Elite Dangerous journal folder.")
        log.warning('Run again with:  --journal-dir "path/to/Saved Games/Frontier Developments/Elite Dangerous"')
        for c in config.candidate_journal_dirs():
            log.info("  looked in: %s", c)

    db_path = Path(args.db) if args.db else config.data_dir() / "logbook.sqlite"
    core = Core(journal_dir, db_path, cfg, "standalone", rebuild=args.rebuild)
    app, overlay_state = core.app, core.overlay_state
    t0 = time.time()
    quit_with_browser = bool(cfg.get("exit_when_browser_closes", True)) and not args.keep_running
    app.quit_with_browser = quit_with_browser
    try:
        httpd = core.start(serve_in_thread=False)
    except OSError as e:
        log.error("Could not start web server on port %s: %s (already running?)", cfg["port"], e)
        return 1
    threading.Thread(target=overlay_runner, args=(overlay_state, int(cfg["port"])), name="overlay", daemon=True).start()
    threading.Thread(target=watch_tabs, args=(app, httpd), name="tabwatch", daemon=True).start()
    url = f"http://127.0.0.1:{cfg['port']}/"
    log.info("ED Slipstream %s ready at %s  (Ctrl+C to quit%s)", __version__, url,
             ", or just close the browser tab" if quit_with_browser else "")
    if cfg.get("open_browser", True) and not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if getattr(overlay_state, 'proc', None):
            overlay_state.proc.terminate()
        core.stop()
        log.info("Bye, Commander. (%.0fs)", time.time() - t0)
    return 0


def overlay_runner(state, port: int) -> None:
    """Start the in-game overlay window when Settings asks for it, stop it when not, and say why if it can't run.
    Everything it does is written to the terminal as "overlay: ..." lines."""
    import subprocess
    proc, quick_deaths, log_file = None, 0, config.data_dir() / "overlay.log"
    last_mode, started, last_why = None, 0.0, None

    def pump(p):
        for raw in p.stderr:
            line = raw.rstrip()
            if line:
                log.info("overlay window: %s", line)
                state.last_line = line
        p.stderr.close()

    while True:
        time.sleep(1)
        mode = state.cfg["mode"]
        if mode != last_mode:
            log.info("overlay: mode is %r%s", mode, "" if mode in ("game", "both") else " (no window needed)")
            last_mode = mode
        want = mode in ("game", "both")
        if proc and proc.poll() is not None:                     # it closed or crashed
            log.warning("overlay: window process exited with code %s after %.0fs", proc.returncode, time.time() - started)
            quick_deaths += 1 if time.time() - started < 10 else 0
            proc = state.proc = None
            if quick_deaths >= 3:
                state.error = f"The overlay window keeps closing. Last message: {getattr(state, 'last_line', '')}".strip()
                log.error("overlay: giving up after 3 quick exits. %s (change the mode in Settings to try again)", state.error)
        if not want:
            quick_deaths = 0
            if proc:
                log.info("overlay: closing the window")
                proc.terminate()
                proc = state.proc = None
            state.error = None
            continue
        if proc or quick_deaths >= 3:
            continue
        ok, why = tk_available()
        if not ok:
            state.error = why
            if why != last_why:
                log.error("overlay: cannot start the window. %s Start ED Slipstream with ./run.sh on NixOS, or install your Python's tk package.", why)
                last_why = why
            continue
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent.parent) + os.pathsep + os.environ.get("PYTHONPATH", ""))
        log.info("overlay: starting the window (%s -m edslipstream.overlay --port %s)", sys.executable, port)
        try:
            proc = subprocess.Popen([sys.executable, "-m", "edslipstream.overlay", "--port", str(port)], env=env,
                                    stderr=subprocess.PIPE, text=True, bufsize=1)
            state.proc, started, state.error = proc, time.time(), None
            threading.Thread(target=pump, args=(proc,), name="overlay-log", daemon=True).start()
        except OSError as e:
            state.error = f"Could not start the overlay window: {e}"
            log.error("overlay: %s", state.error)


TAB_GRACE = 8        # seconds with no open tab before quitting (lets a page reload)
TAB_STALE = 150      # a tab that stops answering this long is treated as closed (hidden tabs are slow)


def watch_tabs(app, httpd) -> None:
    """Quit once the last browser tab has gone. Only starts counting after a tab first connects."""
    last = time.monotonic()
    while True:
        time.sleep(1)
        now = time.monotonic()
        if now - last > 15:           # the PC was asleep: give open tabs a chance to check in again
            with app.tabs_lock:
                for k in app.tabs:
                    app.tabs[k] = now
        last = now
        keep = app.overlay.cfg["mode"] in ("game", "both")        # the in-game overlay needs us running without a browser
        if app.quit_with_browser and not keep and app.should_quit(now, TAB_GRACE, TAB_STALE):
            log.info("Browser closed, shutting down.")
            httpd.shutdown()
            return


if __name__ == "__main__":
    sys.exit(main())
