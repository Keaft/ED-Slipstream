"""Replay a recorded journal through the overlay, to try the popups without playing.

A replay never touches your real database. It builds a scratch one in a temporary folder, seeds it with your
earlier journals (so missions you had open are known), then feeds the chosen journal in line by line at a
sped-up pace, as if it were happening now. Event times are rewritten to "now" so the popups time out normally.
The overlay (the window over the game or the web page) shows the replay instead of live play until it ends or
you stop it. Nothing is sent to the game, and nothing here reads or writes game files.
"""
from __future__ import annotations

import logging
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import db as dbmod
from .journal import EVENT_RE, Ingestor, journal_sort_key
from .overlaystate import OverlayState, clean

log = logging.getLogger("edslipstream")

TS_SUB = re.compile(rb'("timestamp"\s*:\s*")[^"]*(")')
MAX_GAP = 2.5          # seconds: long quiet stretches in the recording are cut to this (before speed-up)
SEED_FILES = 20        # earlier journals read first, so open missions and stacks are known
LINGER = 45            # seconds the last popups stay up after the recording ends
STUB = 'Journal.2000-01-01T000000.01.log'


def _ts(line: bytes) -> datetime | None:
    m = re.search(rb'"timestamp"\s*:\s*"([^"]+)"', line[:120])
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1).decode(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def list_journals(journal_dir: Path | None, limit: int = 25) -> list[dict]:
    if not journal_dir or not Path(journal_dir).is_dir():
        return []
    files = sorted(Path(journal_dir).glob("Journal.*.log"), key=journal_sort_key)[-limit:]
    out = []
    for f in reversed(files):
        try:
            st = f.stat()
        except OSError:
            continue
        out.append({"name": f.name, "size": st.st_size, "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M")})
    return out


class Replay:
    def __init__(self, journal_dir: Path, cfg: dict):
        self.journal_dir = Path(journal_dir)
        self.cfg = cfg
        self.dir: Path | None = None
        self.db = None
        self.ing: Ingestor | None = None
        self.state: OverlayState | None = None
        self.cmdr: str | None = None
        self.file = ""
        self.speed = 1.0
        self.progress = 0.0
        self.running = False
        self.active = False
        self.error: str | None = None
        self.ended_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ control
    def start(self, file: str, speed: float = 5.0, skip_minutes: float = 0.0, overlay_cfg: dict | None = None) -> None:
        self.stop()
        src = self.journal_dir / Path(file).name          # a file name only: nothing outside the journal folder
        if not src.is_file() or not src.name.startswith("Journal.") or not src.name.endswith(".log"):
            raise ValueError(f"no such journal: {file}")
        self.file, self.speed = src.name, max(0.5, min(60.0, float(speed)))
        self.error, self.progress, self.cmdr = None, 0.0, None
        self.dir = Path(tempfile.mkdtemp(prefix="edslipstream-replay-"))
        self._stop.clear()
        self.running = self.active = True
        self._thread = threading.Thread(target=self._run, args=(src, max(0.0, float(skip_minutes)), overlay_cfg), name="edslipstream-replay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=5)
        self.running = self.active = False
        self._cleanup()

    def _cleanup(self) -> None:
        d, self.dir, self.db, self.ing = self.dir, None, None, None
        if d:
            shutil.rmtree(d, ignore_errors=True)

    def status(self) -> dict:
        return {"active": self.active, "running": self.running, "file": self.file, "speed": self.speed,
                "progress": round(self.progress, 3), "error": self.error, "cmdr": self.cmdr}

    # ------------------------------------------------------------ the replay itself
    def _run(self, src: Path, skip_minutes: float, overlay_cfg) -> None:
        try:
            dbmod.init(self.dir / "replay.db")
            self.db = dbmod.Database(self.dir / "replay.db")
            self.ing = Ingestor(self.db, self.dir)
            self.state = OverlayState(clean(overlay_cfg or self.cfg))
            inner = self.state.listener

            def listener(conn, cmdr, e, line):
                self.cmdr = cmdr
                inner(conn, cmdr, e, line)
            self.ing.listeners.append(listener)
            # earlier journals first (history import: no popups), so open missions are known
            (self.dir / STUB).write_text('{"timestamp":"2000-01-01T00:00:00Z","event":"Fileheader","part":1}\n')
            earlier = [f for f in sorted(self.journal_dir.glob("Journal.*.log"), key=journal_sort_key) if f.name != src.name]
            older = [f for f in earlier if journal_sort_key(f) < journal_sort_key(src)][-SEED_FILES:]
            for f in older:
                shutil.copyfile(f, self.dir / f.name)
            self.ing.scan()
            lines = [l for l in src.read_bytes().splitlines() if l.strip()]
            out = self.dir / src.name
            out.write_bytes(b"")
            first = next((t for t in map(_ts, lines) if t), None)
            prev = first
            began = time.monotonic()
            for i, line in enumerate(lines):
                if self._stop.is_set():
                    return
                t = _ts(line)
                if t and prev:
                    gap = (t - prev).total_seconds()
                    fast_forward = first and (t - first).total_seconds() < skip_minutes * 60
                    if gap > 0 and not fast_forward:
                        self._stop.wait(min(gap, MAX_GAP) / self.speed)
                    prev = t
                if self._stop.is_set():
                    return
                now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ").encode()
                with open(out, "ab") as fh:
                    fh.write(TS_SUB.sub(rb"\g<1>" + now + rb"\g<2>", line, count=1) + b"\n")
                self.ing.scan()
                self.progress = (i + 1) / len(lines)
                if t and first and time.monotonic() - began > 3:       # per-hour figures would look speeded up: scale them back
                    self.state.rate_scale = max(1.0, (t - first).total_seconds() / (time.monotonic() - began))
            self.ended_at = time.time()
            self.running = False
            self._stop.wait(LINGER)
        except Exception as e:                     # a replay is a test tool: say what went wrong, don't crash the app
            log.exception("replay failed")
            self.error = f"{type(e).__name__}: {e}"
        finally:
            self.running = False
            if not self.error:
                self.active = False

    # ------------------------------------------------------------ what the overlay shows meanwhile
    def lines_for(self, real_cfg: dict) -> dict | None:
        st, db = self.state, self.db
        if not (self.active and st and db and self.cmdr):
            return None
        with st.lock:
            st.cfg = clean(real_cfg)           # the same toggles as the real overlay, applied at once
        try:
            return st.snapshot(db.conn, self.cmdr, True)
        except Exception:
            log.exception("replay snapshot failed")
            return None
