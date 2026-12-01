"""EDSM lookups for the colonisation planner: opt-in, cached, one request at a time and spaced out.

Reads only. A system's bodies are asked for once and kept for a week (an empty or failed answer for an hour), so
planning around the same start system again costs EDSM nothing. The caller decides how many to ask for per search.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://www.edsm.net"
TTL = timedelta(days=7)
TTL_EMPTY = timedelta(hours=1)
GAP = 1.5            # seconds between requests


def _now() -> datetime:
    return datetime.now(timezone.utc)


def normalise_bodies(system: str, data: dict) -> list[dict]:
    """EDSM's bodies answer -> rows shaped like the `bodies` table (source 'edsm')."""
    out = []
    for b in (data or {}).get("bodies") or []:
        bid = b.get("bodyId")
        if bid is None:
            continue
        kind = (b.get("type") or "").lower()
        if kind not in ("star", "planet"):
            continue
        atmo = (b.get("atmosphereType") or "").strip().lower()
        sub = b.get("subType") or ""
        row = {"address": (data or {}).get("id64"), "body_id": bid, "system": system, "name": b.get("name"), "kind": kind, "subtype": sub,
               "dist_ls": b.get("distanceToArrival")}
        if kind == "planet":
            row.update(landable=int(bool(b.get("isLandable"))), gravity_g=b.get("gravity"), temp_k=b.get("surfaceTemperature"),
                       radius_km=b.get("radius"), atmosphere=int(bool(atmo) and not atmo.startswith("no atmosphere")),
                       terraformable=int("candidate" in (b.get("terraformingState") or "").lower()),
                       volcanism=int(bool(b.get("volcanismType")) and "no volcanism" not in b["volcanismType"].lower()),
                       reserve=(b.get("reserveLevel") or "").replace("Resources", "") or None,
                       rings=json.dumps([r.get("type") for r in (b.get("rings") or []) if r.get("type")]))
        out.append(row)
    return out


class EdsmClient:
    def __init__(self, version: str = "", opener=None, base: str = BASE):
        self.base, self.agent = base, f"ED-Slipstream/{version}"
        self._open = opener or self._http
        self._last = 0.0
        self._lock = threading.Lock()
        self.requests = 0                              # how many this process has made, for the status line

    def _http(self, url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": self.agent, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read(4_000_000)

    def _get(self, conn, key: str, url: str, now: datetime | None = None, sleep=time.sleep):
        """Cached JSON GET. Returns (data or None, asked_edsm)."""
        now = now or _now()
        row = conn.execute("SELECT ts, body FROM edsm_cache WHERE key=?", (key,)).fetchone()
        if row:
            age = now - datetime.fromisoformat(row["ts"])
            data = json.loads(row["body"])
            if age < (TTL if data else TTL_EMPTY):
                return data, False
        with self._lock:
            wait = GAP - (time.monotonic() - self._last)
            if wait > 0:
                sleep(wait)
            try:
                data = json.loads(self._open(url))
            except Exception:
                data = None
            self._last = time.monotonic()
            self.requests += 1
        if data is None and row:                       # offline: an old answer beats none
            return json.loads(row["body"]), False
        with conn:
            conn.execute("INSERT OR REPLACE INTO edsm_cache(key, ts, body) VALUES(?,?,?)",
                         (key, now.isoformat(), json.dumps(data or {})))
        return (data or None), True

    def bodies(self, conn, system: str, now=None, sleep=time.sleep):
        q = urllib.parse.urlencode({"systemName": system})
        data, asked = self._get(conn, f"bodies:{system.lower()}", f"{self.base}/api-system-v1/bodies?{q}", now, sleep)
        rows = normalise_bodies(system, data) if data else []
        if rows:
            with conn:
                for r in rows:
                    r["address"] = r["address"] or 0
                    cols = list(r)
                    conn.execute(f"INSERT OR REPLACE INTO bodies({','.join(cols)}, source, ts) VALUES({','.join('?' * len(cols))}, 'edsm', ?)",
                                 [*r.values(), (now or _now()).isoformat()])
        return rows, asked

    def sphere(self, conn, name: str, radius: float, now=None, sleep=time.sleep):
        """Systems around `name` with coordinates and population; stored into `systems` / `psys`."""
        q = urllib.parse.urlencode({"systemName": name, "radius": int(min(radius, 100)), "showCoordinates": 1, "showInformation": 1, "showId": 1})
        data, asked = self._get(conn, f"sphere:{name.lower()}:{int(radius)}", f"{self.base}/api-v1/sphere-systems?{q}", now, sleep)
        n = 0
        if isinstance(data, list):
            with conn:
                for s in data:
                    c = s.get("coords") or {}
                    if s.get("name") and all(k in c for k in "xyz"):
                        conn.execute("INSERT OR REPLACE INTO systems(name, x, y, z) VALUES(?,?,?,?)", (s["name"], c["x"], c["y"], c["z"]))
                        n += 1
                    pop = (s.get("information") or {}).get("population")
                    if s.get("id64") and pop is not None:
                        conn.execute("INSERT OR REPLACE INTO psys(address, name, population, ts) VALUES(?,?,?,?)",
                                     (s["id64"], s["name"], pop, (now or _now()).isoformat()))
        return n, asked

    def system(self, conn, name: str, now=None, sleep=time.sleep):
        """One system's coordinates (when we do not know where it is)."""
        q = urllib.parse.urlencode({"systemName": name, "showCoordinates": 1, "showInformation": 1, "showId": 1})
        data, asked = self._get(conn, f"system:{name.lower()}", f"{self.base}/api-v1/system?{q}", now, sleep)
        c = (data or {}).get("coords") or {}
        if (data or {}).get("name") and all(k in c for k in "xyz"):
            with conn:
                conn.execute("INSERT OR REPLACE INTO systems(name, x, y, z) VALUES(?,?,?,?)", (data["name"], c["x"], c["y"], c["z"]))
            return data["name"], asked
        return None, asked
