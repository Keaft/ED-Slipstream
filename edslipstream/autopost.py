"""Keeps the carrier's Discord status message up to date, by editing one message in a channel.

How it connects: Discord can give any channel a *webhook* (Channel settings > Integrations > Webhooks >
New Webhook > Copy Webhook URL). Posting to it needs no bot, no login and no permissions beyond that
URL, and the same URL can edit the message it posted. So "connect to a server and channel" means
pasting that URL once. The URL is a password for that channel: it is kept in ED Slipstream's config file
on this PC, shown only masked, and never written to the log.

What it does, about every 5 seconds:
  1. Looks at where the carrier is (journal: jumps, booked jumps; Frontier reading) and, if "follow the
     carrier" is on, moves the calculator's status to match (see carriercalc.suggest_state).
  2. If the finished message text has changed since it was last sent, edits the channel's message
     (or posts it the first time, or again if someone deleted it).
"""
from __future__ import annotations

import calendar
import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

from . import carriercalc, queries
from .carriercalc import _same

log = logging.getLogger("edslipstream")

URL_RE = re.compile(r"^https://(?:(?:ptb\.|canary\.)?discord(?:app)?\.com)/api(?:/v\d+)?/webhooks/(\d+)/([\w-]+)/?$")
USER_AGENT = "ED-Slipstream (local carrier status, https://github.com/)"
TICK = 5.0


def valid_url(url: str) -> bool:
    return bool(URL_RE.match((url or "").strip()))


def mask(url: str) -> str:
    m = URL_RE.match((url or "").strip())
    return f"…/webhooks/{m.group(1)}/{m.group(2)[:4]}…" if m else ""


class DiscordError(Exception):
    def __init__(self, msg: str, status: int = 0, retry_after: float = 0.0):
        super().__init__(msg)
        self.status, self.retry_after = status, retry_after


def _request(method: str, url: str, body: dict | None = None, timeout: float = 15.0) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            info = json.loads(e.read() or b"{}")
        except ValueError:
            info = {}
        raise DiscordError(str(info.get("message") or e.reason or "HTTP error"), e.code,
                           float(info.get("retry_after") or e.headers.get("Retry-After") or 0)) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise DiscordError(f"could not reach Discord ({getattr(e, 'reason', e)})") from None


def send(url: str, text: str, message_id: str | None) -> str:
    """Edit the message if we have one, otherwise post it. Returns the message id.
    A message someone deleted (404) is posted again."""
    payload = {"content": text, "allowed_mentions": {"parse": []}}
    base = url.strip().rstrip("/")
    if message_id:
        try:
            _request("PATCH", f"{base}/messages/{message_id}", payload)
            return message_id
        except DiscordError as e:
            if e.status != 404:
                raise
    return str(_request("POST", f"{base}?wait=true", payload).get("id") or "")


def _epoch(ts) -> int | None:
    try:
        return calendar.timegm(time.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


class Updater:
    """Background thread. `get`/`put` read and write the discord section of the config."""

    def __init__(self, database, lock, progress, get, put, interval: float = TICK):
        self.db, self.lock, self.progress, self.get, self.put, self.interval = database, lock, progress, get, put, interval
        self.strict = True               # tests turn this off to use a local fake server
        self.status = {"ok": None, "text": "", "ts": None}
        self._seen = None
        self._retry = 0.0
        self._stop = threading.Event()
        self._thread = None
        self._wake = threading.Event()

    # ---- the pieces, each usable on its own (and by the tests)
    def where(self, conn, cmdr: str) -> dict | None:
        info = queries.carrier_info(conn, cmdr)
        car = info.get("carrier")
        if not car:
            return None
        fr = info.get("frontier") or {}
        here = car.get("system") or fr.get("system")
        stock = {carriercalc.norm(x.get("name")): x.get("stock") or 0 for x in fr.get("sales") or []}
        for x in fr.get("purchases") or []:         # goods bought through a purchase order are in the hold too
            k = carriercalc.norm(x.get("name"))
            stock[k] = max(stock.get(k, 0), (x.get("total") or 0) - (x.get("outstanding") or 0))
        # a Frontier reading only says what is loaded if it was taken where the carrier is now
        return {"system": here, "jump_to": car.get("jump_to"), "jump_at": _epoch(car.get("jump_at")), "_info": info,
                "stock": stock, "stock_system": bool(fr and _same(fr.get("system"), here) and not car.get("jump_to"))}

    def follow(self, conn, cmdr: str) -> dict:
        """Move the calculator's status to the carrier's. Returns the (possibly updated) saved params."""
        saved = queries.carrier_calc_saved(conn)
        p = carriercalc.clean(saved)
        w = self.where(conn, cmdr)
        if w:
            self.remember_prices(conn, p, w["_info"].get("frontier"))
        if not (p["auto_state"] and w):
            return p
        sp = carriercalc.space(w["_info"].get("carrier"), w["_info"].get("frontier"))
        w["target"] = sp["amount"] if p["cargo_auto"] and sp else p["cargo"]
        got = carriercalc.suggest_state(p, w)
        if got and (got[0] != p["state"] or (got[1] and got[1] != p["arrival"])):
            p["state"] = got[0]
            if got[1]:
                p["arrival"] = got[1]
            with conn:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('carrier_calc', ?)", (json.dumps(p),))
        return p

    def remember_prices(self, conn, p: dict, frontier: dict | None) -> None:
        """Keep the carrier's real order prices (the game does not always accept the exact figure you wanted)."""
        prev = queries.carrier_actual_saved(conn)
        new = carriercalc.observe_actual(p, frontier, prev)
        if new != prev:
            with conn:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('carrier_actual', ?)", (json.dumps(new),))

    def compose(self, conn, cmdr: str) -> str:
        p = self.follow(conn, cmdr)
        w = self.where(conn, cmdr)
        sp = carriercalc.space((w or {}).get("_info", {}).get("carrier"), (w or {}).get("_info", {}).get("frontier"))
        return carriercalc.full_message(carriercalc.calculate(p, sp, queries.carrier_actual_saved(conn))["messages"])

    def tick(self, force: bool = False, new: bool = False) -> dict:
        cfg = dict(self.get() or {})
        url = cfg.get("url") or ""
        cmdr = self.progress.current_cmdr
        if not cmdr:
            return self.status
        with self.lock:
            text = self.compose(self.db.conn, cmdr)
        if not url or (self.strict and not valid_url(url)):
            return self.status
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
        if not (force or new) and (not cfg.get("auto") or digest == cfg.get("last")):
            return self.status
        if time.time() < self._retry and not (force or new):
            return self.status
        try:
            had = None if new else cfg.get("message_id")
            mid = send(url, text, had)
            cfg.update(message_id=mid, last=digest)
            self.put(cfg)
            self.status = {"ok": True, "text": "Message updated." if had and had == mid else "Posted a new message.",
                           "ts": time.time()}
        except DiscordError as e:
            if e.status == 429:
                self._retry = time.time() + max(e.retry_after, 1.0)
            self.status = {"ok": False, "text": f"Discord said no: {e}" if e.status else str(e), "ts": time.time()}
            log.warning("Discord update failed: %s", self.status["text"])      # never the URL
        return self.status

    # ---- thread
    def poke(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("Discord updater error")
            self._wake.wait(self.interval)
            self._wake.clear()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="edslipstream-discord", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
