"""Reads the game's journal files incrementally.

The key to a fast start: for every journal file we remember how many bytes we've
already processed. On start-up (and every second while running) we only read the
bytes written since then. The first ever run imports your whole history once.

Each line is a JSON event like {"timestamp": "...", "event": "Bounty", ...}.
Feature modules register handlers for the events they care about; everything else
is skipped without even being JSON-decoded.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import eventlog

log = logging.getLogger(__name__)

EVENT_RE = re.compile(rb'"event"\s*:\s*"([A-Za-z0-9_]+)"')
TS_RE = re.compile(rb'"timestamp"\s*:\s*"([^"]+)"')
BACKFILL_FILES = 3          # how many recent journal files seed an empty live log

Handler = Callable[["Context", dict], None]
_HANDLERS: dict[str, list[Handler]] = defaultdict(list)


def on(*events: str):
    """Decorator: @on("Bounty") registers a function for that journal event."""
    def deco(fn: Handler) -> Handler:
        for ev in events:
            _HANDLERS[ev].append(fn)
        return fn
    return deco


IDLE_CAP = 20 * 60        # seconds without a recorded event before the stretch counts as away rather than play


def _parse_iso(ts):
    from datetime import datetime
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


@dataclass
class Context:
    """What a handler gets alongside the event."""
    conn: sqlite3.Connection
    cmdr: str
    file: str
    live: bool                  # False while importing history, True for new lines
    extra: dict = field(default_factory=dict)

    # small helpers for the generic key/value state table
    def set_state(self, key: str, value, ts: str | None = None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO state(cmdr, key, value, ts) VALUES(?,?,?,?)",
            (self.cmdr, key, json.dumps(value), ts))

    def get_state(self, key: str, default=None):
        row = self.conn.execute("SELECT value FROM state WHERE cmdr=? AND key=?",
                                (self.cmdr, key)).fetchone()
        return json.loads(row["value"]) if row and row["value"] is not None else default

    def clear_state(self, key: str) -> None:
        self.conn.execute("DELETE FROM state WHERE cmdr=? AND key=?", (self.cmdr, key))


def journal_sort_key(p: Path):
    # Journal.YYMMDDHHMMSS.01.log (pre-2022) sorts before Journal.YYYY-MM-DDTHHMMSS.01.log
    name = p.name
    new_style = "-" in name.split(".")[1] if name.count(".") >= 2 else False
    return (1 if new_style else 0, name)


@dataclass
class Progress:
    total_files: int = 0
    done_files: int = 0
    importing: bool = False
    last_event_ts: str | None = None
    current_cmdr: str | None = None
    version: int = 0            # bumps whenever anything changed; the UI watches it
    journal_version: int = 0    # bumps only when new journal lines were processed


class Ingestor:
    def __init__(self, db, journal_dir: Path | None):
        self.db = db
        self.journal_dir = journal_dir
        self.progress = Progress()
        self._stop = threading.Event()
        self._wake = threading.Event()         # poke(): look at the journal now instead of waiting for the next tick
        self._lock = threading.Lock()   # serialises writes (ingest vs. UI calibrations)
        # Called as listener(conn, cmdr, event_dict, raw_line) for every LIVE event (never the history import).
        self.listeners: list = []
        self.game_version: tuple = (None, None)       # (gameversion, build) from the newest Fileheader

    @property
    def lock(self):
        return self._lock

    # ------------------------------------------------------------------ files
    def journal_files(self) -> list[Path]:
        if not self.journal_dir or not self.journal_dir.is_dir():
            return []
        return sorted(self.journal_dir.glob("Journal.*.log"), key=journal_sort_key)

    def scan(self) -> bool:
        """Process anything new. Returns True if something changed."""
        files = self.journal_files()
        conn = self.db.conn
        known = {r["name"]: (r["offset"], r["cmdr"])
                 for r in conn.execute("SELECT name, offset, cmdr FROM files")}
        todo = []
        for f in files:
            try:
                size = f.stat().st_size
            except OSError:
                continue
            off = known.get(f.name, (0, None))[0]
            if size > off:
                todo.append(f)
        if files:
            self.progress.current_cmdr = self._newest_cmdr(conn, files)
        if not todo:
            return False

        first_run = len(known) == 0 or len(todo) > 3
        if first_run:
            log.info("Reading %d journal file(s) (%d already known)", len(todo), len(known))
        self.progress.importing = first_run
        self.progress.total_files = len(todo)
        self.progress.done_files = 0
        changed = False
        for f in todo:
            if self._stop.is_set():
                break
            off, cmdr = known.get(f.name, (0, None))
            live = not first_run
            try:
                with self._lock:
                    changed |= self._process_file(conn, f, off, cmdr, live)
            except Exception:
                # one bad file must not stall the rest or leave the "importing" banner up for good
                log.exception("Could not read %s; carrying on with the other journals", f.name)
            self.progress.done_files += 1
        self.progress.importing = False
        self.progress.current_cmdr = self._newest_cmdr(conn, files)
        if changed:
            self.progress.version += 1
            self.progress.journal_version += 1
        return changed

    @staticmethod
    def _newest_cmdr(conn, files) -> str | None:
        for f in reversed(files):
            row = conn.execute("SELECT cmdr FROM files WHERE name=?", (f.name,)).fetchone()
            if row and row["cmdr"]:
                return row["cmdr"]
        return None

    def _count_idle(self, conn, cmdr: str, ev: str, ts: str, prev: dict) -> None:
        """Time between two events longer than IDLE_CAP is the player away from the keyboard, not play: it is added to the
        session's idle_s (beyond the cap), so hourly figures can be shown per hour of actual play."""
        before = prev.get(cmdr)
        prev[cmdr] = ts
        if ev == "LoadGame":
            return
        s = conn.execute("SELECT id, last_ts FROM sessions WHERE cmdr=? AND end_ts IS NULL ORDER BY start_ts DESC, id DESC LIMIT 1", (cmdr,)).fetchone()
        if not s:
            return
        a = _parse_iso(before or s["last_ts"])
        b = _parse_iso(ts)
        if a and b and (b - a).total_seconds() > IDLE_CAP:
            conn.execute("UPDATE sessions SET idle_s=idle_s+? WHERE id=?", (int((b - a).total_seconds() - IDLE_CAP), s["id"]))

    def _process_file(self, conn, path: Path, offset: int, cmdr: str | None, live: bool) -> bool:
        try:
            with open(path, "rb") as fh:
                fh.seek(offset)
                data = fh.read()
        except OSError as e:
            log.warning("Cannot read %s: %s", path, e)
            return False
        end = data.rfind(b"\n")
        if end < 0:
            return False                     # only a partial line so far; wait
        chunk = data[: end + 1]
        last_ts_by_cmdr: dict[str, str] = {}
        idle_prev: dict[str, str] = {}       # the last event seen per commander, for telling play from idling
        act_ts: dict[str, str] = {}          # the last real in-game event per commander (not the Commander line every file opens with)
        log_rows: list[tuple] = []           # for the live log (only filled when live)
        with conn:                           # one transaction per file chunk
            for line in chunk.splitlines():
                if not line.strip():
                    continue
                m = EVENT_RE.search(line, 0, 200)
                if not m:
                    continue
                ev = m.group(1).decode()
                handled = ev in _HANDLERS or ev in ("Commander", "LoadGame", "Fileheader")
                if not handled and not live:
                    continue                 # history import: skip without parsing (this is what makes it fast)
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if ev == "Fileheader":
                    cmdr = None
                    self.game_version = (e.get("gameversion"), e.get("build"))
                    continue
                if ev == "Commander":
                    cmdr = e.get("Name") or cmdr
                elif ev == "LoadGame":
                    cmdr = e.get("Commander") or cmdr
                if not cmdr:
                    continue
                ts = e.get("timestamp", "")
                if live and ev not in eventlog.NO_STORE:
                    log_rows.append((cmdr, ts, ev, line.decode("utf-8", "replace")))
                if live and self.listeners:
                    for fn in self.listeners:
                        try:
                            fn(conn, cmdr, e, line.decode("utf-8", "replace"))
                        except Exception:
                            log.exception("Listener failed on %s", ev)
                if not handled:
                    self.progress.last_event_ts = ts     # logged only; no feature cares
                    continue
                if ev in ("Commander", "LoadGame"):
                    self._touch_commander(conn, cmdr, e, ts)
                ctx = Context(conn, cmdr, path.name, live, {"prev_ts": act_ts.get(cmdr)})     # when the last handled event was, for crash recovery
                for h in _HANDLERS.get(ev, ()):
                    try:
                        h(ctx, e)
                    except Exception:
                        log.exception("Handler %s failed on %s in %s", h.__name__, ev, path.name)
                last_ts_by_cmdr[cmdr] = ts
                if ev != "Commander":
                    act_ts[cmdr] = ts
                    try:
                        self._count_idle(conn, cmdr, ev, ts, idle_prev)
                    except Exception:
                        log.exception("Could not work out idle time")
                self.progress.last_event_ts = ts
            if log_rows:
                conn.executemany("INSERT INTO event_log(cmdr, ts, event, data) VALUES(?,?,?,?)", log_rows)
                eventlog.trim(conn)
            for c, ts in last_ts_by_cmdr.items():
                conn.execute("UPDATE commanders SET last_seen=? WHERE name=?", (ts, c))
                conn.execute(
                    "UPDATE sessions SET last_ts=? WHERE id=(SELECT MAX(id) FROM sessions WHERE cmdr=?) "
                    "AND end_ts IS NULL", (ts, c))
            conn.execute("INSERT OR REPLACE INTO files(name, offset, cmdr) VALUES(?,?,?)",
                         (path.name, offset + end + 1, cmdr))
        return bool(last_ts_by_cmdr) or bool(log_rows)

    @staticmethod
    def _touch_commander(conn, cmdr: str, e: dict, ts: str) -> None:
        conn.execute("INSERT OR IGNORE INTO commanders(name, first_seen, last_seen) VALUES(?,?,?)",
                     (cmdr, ts, ts))
        fid = e.get("FID")
        if fid:
            conn.execute("UPDATE commanders SET fid=? WHERE name=?", (fid, cmdr))

    def backfill_log(self, files_to_read: int = BACKFILL_FILES) -> int:
        """Seed an empty live log from the newest journal files, so the Log tab isn't blank
        and shows your previous sessions. Does nothing if the log already has rows (so a
        --rebuild never duplicates it). Reads only what scan() has already accounted for, plus
        files it hasn't seen (scan() imports those without logging), so nothing is logged twice.
        """
        conn = self.db.conn
        with self._lock:
            if conn.execute("SELECT 1 FROM event_log LIMIT 1").fetchone():
                return 0
            known = {r["name"]: r["offset"] for r in conn.execute("SELECT name, offset FROM files")}
            rows: list[tuple] = []
            for f in self.journal_files()[-files_to_read:]:
                try:
                    data = f.read_bytes()
                except OSError:
                    continue
                if f.name in known:
                    data = data[: known[f.name]]
                end = data.rfind(b"\n")
                if end < 0:
                    continue
                cmdr = None
                for line in data[: end + 1].splitlines():
                    m = EVENT_RE.search(line, 0, 200)
                    if not m:
                        continue
                    ev = m.group(1).decode()
                    if ev == "Fileheader":
                        cmdr = None
                        continue
                    if ev in ("Commander", "LoadGame"):
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue
                        cmdr = e.get("Name" if ev == "Commander" else "Commander") or cmdr
                    t = TS_RE.search(line, 0, 200)
                    if cmdr and t and ev not in eventlog.NO_STORE:
                        rows.append((cmdr, t.group(1).decode(), ev, line.decode("utf-8", "replace")))
            if rows:
                with conn:
                    conn.executemany("INSERT INTO event_log(cmdr, ts, event, data) VALUES(?,?,?,?)", rows)
                    eventlog.trim(conn)
                self.progress.version += 1
                self.progress.journal_version += 1
            return len(rows)

    # ------------------------------------------------------------------ loop
    def run_forever(self, interval: float = 1.0) -> None:
        try:
            self.backfill_log()
        except Exception:
            log.exception("Could not seed the live log from recent journals")
        while not self._stop.is_set():
            try:
                self.scan()
            except Exception:
                log.exception("Journal scan failed")
            self._wake.wait(interval)
            self._wake.clear()

    def poke(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()


def bump(ingestor: Ingestor) -> None:
    ingestor.progress.version += 1


def now_ts() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
