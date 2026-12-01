"""Colonisation: reading a build's shared project from Raven Colonial (ravencolonial.com), read-only.

Raven Colonial is where commanders share a build. The EDMC plugins for it, and SrvSurvey, look a project up with
one unauthenticated GET (system address + station ID) and push needs and deliveries back; no key is needed for that.
ED Slipstream only ever does the lookup, only if you turn it on, and only for sites you have visited:
  * one request per site when you open the tab, then cached for a few minutes;
  * a manual refresh is held back to one per half minute;
  * nothing is sent but the system address and station ID in the URL, and nothing is written there.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

SITE = "https://ravencolonial.com"
API = "https://ravencolonial100-awcbdvabgze4c5cq.canadacentral-01.azurewebsites.net"
TTL_OK = 300          # seconds a found (or not-found) answer is reused
TTL_ERR = 60          # seconds before trying again after a failure
MIN_FORCE = 30        # a manual refresh no more often than this
KEEP = ("buildId", "buildName", "buildType", "architect", "complete", "discordLink", "notes", "maxNeed", "systemName", "bodyName")


def build_url(build_id: str) -> str:
    return f"{SITE}/#build={build_id}"


def need_key(name: str | None) -> str:
    """'$steel_name;' -> 'steel': how Raven Colonial spells a commodity."""
    n = (name or "").replace("$", "").replace("_name;", "").replace(";", "")
    return n.lower()


class RavenClient:
    def __init__(self, version: str = "", opener=None, base: str = API):
        self.base = base
        self.agent = f"ED-Slipstream/{version}"
        self._open = opener or self._http
        self._cache: dict[tuple, tuple[float, float, dict]] = {}     # key -> (fetched_at, expires_at, answer)
        self._lock = threading.Lock()

    def _http(self, url: str):
        req = urllib.request.Request(url, headers={"User-Agent": self.agent, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, r.read(2_000_000)

    def lookup(self, system_address: int, market_id: int, force: bool = False, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        key = (int(system_address), int(market_id))
        with self._lock:
            hit = self._cache.get(key)
            if hit and now < hit[1] and not (force and now - hit[0] >= MIN_FORCE):
                return dict(hit[2], cached=True)
            if hit and force and now - hit[0] < MIN_FORCE:
                return dict(hit[2], cached=True)
            answer, ttl = self._fetch(*key)
            self._cache[key] = (now, now + ttl, answer)
            return dict(answer, cached=False)

    def _fetch(self, system_address: int, market_id: int):
        url = f"{self.base}/api/system/{system_address}/{market_id}"
        try:
            status, body = self._open(url)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {"state": "none"}, TTL_OK
            return {"state": "error", "error": f"Raven Colonial answered {e.code}"}, TTL_ERR
        except Exception as e:                         # offline, timeout, DNS ...
            return {"state": "error", "error": f"Could not reach Raven Colonial ({type(e).__name__})"}, TTL_ERR
        if status == 404:
            return {"state": "none"}, TTL_OK
        try:
            p = json.loads(body)
        except ValueError:
            return {"state": "error", "error": "Raven Colonial sent something unreadable"}, TTL_ERR
        if not isinstance(p, dict) or not p.get("buildId"):
            return {"state": "none"}, TTL_OK
        out = {k: p[k] for k in KEEP if k in p}
        c = p.get("commodities")
        if isinstance(c, dict):                        # what is still needed, by lowercase name
            out["needs"] = {str(k).lower(): int(v) for k, v in c.items() if isinstance(v, (int, float))}
        out["url"] = build_url(p["buildId"])
        return {"state": "ok", "project": out}, TTL_OK
