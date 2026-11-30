"""Everything ED Slipstream needs to run, whether on its own (`python -m edslipstream`) or inside EDMarketConnector.

`Core` owns the database, the journal reader, the live-file reader, the overlay settings and the web server.
Standalone mode and the EDMC plugin (load.py) differ only in who starts and stops it.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from . import __version__, autopost, config, db, eddn, pricebook
from . import features  # noqa: F401  (registers journal handlers)
from .journal import Ingestor
from .livefiles import LiveFiles
from .overlaystate import OverlayState
from .server import App, serve

log = logging.getLogger("edslipstream")


class Core:
    def __init__(self, journal_dir: Path | None, db_path: Path, cfg: dict, mode: str = "standalone",
                 rebuild: bool = False):
        self.mode, self.cfg, self.journal_dir = mode, cfg, journal_dir
        if db.init(db_path, force_rebuild=rebuild):
            log.info("Building database from journals (first run or upgrade) - this happens once.")
        self.database = db.Database(db_path)
        self.ingestor = Ingestor(self.database, journal_dir)
        self.livefiles = LiveFiles(journal_dir)
        self.overlay_state = OverlayState(cfg.get("overlay"), self._save_overlay)
        self.ingestor.listeners.append(self.overlay_state.listener)
        self.app = App(self.database, self.ingestor, self.livefiles, self.overlay_state)
        self.app.mode = mode
        self.app.config_path = True
        self.eddn = eddn.Listener(db_path, enabled=lambda: bool(self.cfg.get("eddn", True)))
        self.app.eddn, self.app.set_eddn = self.eddn, self._set_eddn
        self.discord = autopost.Updater(self.database, self.ingestor.lock, self.ingestor.progress,
                                        lambda: self.cfg.get("discord") or {}, self._set_discord)
        self.app.discord = self.discord
        self.httpd = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()

    @staticmethod
    def _save_overlay(settings: dict) -> None:
        c = config.load_config()
        c["overlay"] = settings
        config.save_config(c)

    def _set_eddn(self, on: bool) -> None:
        self.cfg["eddn"] = on
        c = config.load_config()
        c["eddn"] = on
        config.save_config(c)

    def _set_discord(self, section: dict) -> None:
        self.cfg["discord"] = section
        c = config.load_config()
        c["discord"] = section
        config.save_config(c)

    def _live_loop(self) -> None:
        while not self._stop.is_set():
            if self.livefiles.poll():
                self.ingestor.progress.version += 1
                try:      # keep the latest commodity prices for the carrier calculator
                    with self.ingestor.lock:
                        pricebook.record(self.database.conn, self.livefiles.get("Market.json"))
                except Exception:
                    log.exception("could not store market prices")
            self._stop.wait(0.5)

    def start(self, serve_in_thread: bool = True):
        """Start reading journals and serving the web page. Raises OSError if the port is taken.
        With serve_in_thread=False the caller runs `core.httpd.serve_forever()` itself."""
        self.httpd = serve(self.app, self.cfg["host"], int(self.cfg["port"]))
        for fn, name in ((self.ingestor.run_forever, "journal"), (self._live_loop, "livefiles")):
            t = threading.Thread(target=fn, name=f"edslipstream-{name}", daemon=True)
            t.start()
            self._threads.append(t)
        self.eddn.start()
        self.discord.start()
        if serve_in_thread:
            t = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.5},
                                 name="edslipstream-web", daemon=True)
            t.start()
            self._threads.append(t)
        return self.httpd

    def stop(self) -> None:
        self._stop.set()
        self.eddn.stop()
        self.discord.stop()
        self.ingestor.stop()
        if self.httpd:
            try:
                self.httpd.shutdown()
            except Exception:
                pass
            self.httpd.server_close()
        for t in self._threads:
            t.join(timeout=3)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.cfg['port']}/"
