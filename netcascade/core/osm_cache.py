"""Disk cache of the Overpass answers of the OSM check (button "Sprawdź końce linii w OSM").

Where it sits
-------------
``dock_widget._check_osm`` → ``runner.osm_cache_path`` (the file next to the lines data:
``<data file>_osm_check_cache.json``) → :class:`OsmCache` → ``osm_check.check_dead_ends``
(``cache=…``): a dead end whose answer is in the cache is judged from it, the others are asked
live and their answers are added to the cache, which is saved after every Overpass query.
Checkbox "Odśwież z OSM" (``refresh=True``): every point is asked live, the answers replace the
cached ones.

Why
---
A live check takes minutes (Overpass mirrors time out, answers are retried) and needs internet.
The check must be repeatable at a presentation without internet and without waiting, and give
the same verdicts as the run that was saved. The cache is per point, so a network built
with other settings reuses what is already known and asks only about new dead ends.

The key of one entry is the profile, both radii and the position of the dead end:
``"power|300|60|53.123456,14.123456"`` (6 decimals ≈ 0.1 m). The value keeps only the OSM elements
within the station radius of that point – exactly what the verdict uses (``osm_check`` drops
everything farther) – with the date and the source of the answer::

    {"version": 1, "description": …, "attribution": …,
     "entries": {key: {"queried_utc": "2026-10-26T23:05:42Z", "source": "<Overpass server>",
                       "osm_base": "<date of the server's OSM data>", "elements": […]}}}

For the raw zachodniopomorskie data the file is seeded from the saved run of 26.10.2026
(``zachodniopomorskie_power_raw_osm_check.json``; ``scripts/seed_osm_cache.py``). OSM data ©
OpenStreetMap contributors, ODbL. Pure Python (json); tests: ``tests/test_osm_check.py``
(``test_cache_*``).

A check abandoned with "Przerwij" (``runner.OsmCheckTask.abandon``) closes its cache
(:meth:`OsmCache.close`): its worker thread may still get an answer from Overpass, but from then on
``put`` and ``save`` do nothing, so it cannot overwrite the file of the next check.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VERSION = 1
#: positions closer than this (degrees, ~0.2 m) are the same dead end (see ``OsmCache.get``)
NEAR_DEG = 2e-6
ATTRIBUTION = "© OpenStreetMap contributors, ODbL 1.0"


def point_key(
    profile_key: str, radius_m: float, line_radius_m: float, lat: float, lon: float
) -> str:
    """Return the cache key of one dead end: profile, radii and position (6 decimals)."""
    return f"{profile_key}|{radius_m:g}|{line_radius_m:g}|{lat:.6f},{lon:.6f}"


def now_utc() -> str:
    """Return the current time as an ISO string in UTC, to the second."""
    now = datetime.now(timezone.utc)  # noqa: UP017 – QGIS with Python < 3.11
    return now.isoformat(timespec="seconds").replace("+00:00", "Z")


class OsmCache:
    """Answers of the OSM check per dead end, kept in a JSON file (see module docstring).

    ``path`` = None keeps the cache in memory only (data without a file, e.g. synthetic layers).
    """

    def __init__(self, path: Path | str | None) -> None:
        self.path = Path(path) if path else None
        self.data: dict[str, Any] = {
            "version": VERSION,
            "description": "Odpowiedzi Overpass z kontroli końców linii w OSM, po jednym wpisie na "
            "ślepy koniec (klucz: profil|promień stacji|promień linii|lat,lon). NetCascade.",
            "attribution": ATTRIBUTION,
            "entries": {},
        }
        if self.path is not None and self.path.is_file():
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if loaded.get("version") == VERSION:
                self.data = loaded
        #: set by :meth:`close` (main thread); ``put`` / ``save`` (worker thread) check it under the lock
        self.closed = False
        self._lock = threading.Lock()

    @property
    def entries(self) -> dict[str, dict[str, Any]]:
        return self.data["entries"]

    def get(self, key: str) -> dict[str, Any] | None:
        """Return the entry of ``key`` (``queried_utc``, ``source``, ``elements``) or None.

        Without an exact match, an entry with the same profile and radii whose point lies within
        ``NEAR_DEG`` (2e-6 degree, ~0.2 m) is taken: another PROJ version can move the converted
        position of the same dead end by a unit of the 6th decimal.
        """
        if key in self.entries:
            return self.entries[key]
        prefix, _, pos = key.rpartition("|")
        lat, lon = (float(v) for v in pos.split(","))
        for k, entry in self.entries.items():
            p2, _, pos2 = k.rpartition("|")
            if p2 != prefix:
                continue
            lat2, lon2 = (float(v) for v in pos2.split(","))
            if abs(lat2 - lat) <= NEAR_DEG and abs(lon2 - lon) <= NEAR_DEG:
                return entry
        return None

    def put(
        self,
        key: str,
        elements: list[dict[str, Any]],
        source: str,
        queried_utc: str,
        osm_base: str = "",
    ) -> None:
        """Store (replace) the answer for ``key``; ``osm_base`` = date of the server's OSM data.

        Does nothing after :meth:`close`.
        """
        with self._lock:
            if self.closed:
                return
            self.entries[key] = {
                "queried_utc": queried_utc,
                "source": source,
                "osm_base": osm_base,
                "elements": elements,
            }

    def save(self) -> None:
        """Write the file (via a temporary file, so an interrupted write leaves the old one).

        Does nothing after :meth:`close`.
        """
        with self._lock:
            if self.path is None or self.closed:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(self.data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
            )
            os.replace(tmp, self.path)

    def close(self) -> None:
        """Stop all later writes: ``put`` and ``save`` do nothing from now on ("Przerwij").

        Waits for a ``save`` that is running in the worker thread, so after ``close`` returns the
        file does not change any more.
        """
        with self._lock:
            self.closed = True
