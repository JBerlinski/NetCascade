"""Seed the disk cache of the OSM check with the saved run of 26.10.2026.

The plugin keeps the Overpass answers of the button "Sprawdź końce linii w OSM" next to the data
(``data/osm/zachodniopomorskie_power_raw_osm_check_cache.json``, one entry per dead end,
``netcascade/core/osm_cache.py``). This script fills it from the saved complete run of 26.10.2026
(``data/osm/zachodniopomorskie_power_raw_osm_check.json``), so the check works at a
presentation without internet and gives the verdicts of that run.

Steps (a Python with PyQGIS – the same reading and coordinate transform as the panel):

1. build the network in the four variants the panel can make with the default "energia" settings:
   with / without the area polygon (``region``) × buffer around source plants 0 m / off;
2. every dead end that was checked on 26.10 (``checked_points`` of the saved file, within 1 m)
   gets an entry with the saved elements within the station radius of it, dated 26.10;
3. ``--live``: the dead ends that were not checked on 26.10 (cut points kept on the border)
   are asked live with the plugin's own code (``runner.check_dead_ends_osm`` with the
   cache: only the missing points go to Overpass) and stored with their date and server.

Usage (repository root; Linux: ``QT_QPA_PLATFORM=offscreen``)::

    python scripts/seed_osm_cache.py [--live [--server URL]]

``--server``: ask only this Overpass server (default ``maps.mail.ru``, whose copy of OSM is current;
another mirror can serve data months old); each query is retried up to 10 times.

Data © OpenStreetMap contributors, ODbL 1.0.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
SAVED = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw_osm_check.json"
VARIANTS = [(nb, nr) for nr in (False, True) for nb in (False, True)]  # (no_buffer, no_region)


def main() -> None:
    """Command-line entry point."""
    from qgis.core import QgsApplication

    args = sys.argv[1:]
    live = "--live" in args
    server = args[args.index("--server") + 1] if "--server" in args else None
    app = QgsApplication([], False)
    app.initQgis()
    from netcascade import runner
    from netcascade.core import osm_check
    from netcascade.core.osm_cache import OsmCache, point_key
    from netcascade.core.profiles import PROFILES

    from control_numbers import build_raw

    osm_check.OVERPASS_URLS = [server or osm_check.OVERPASS_URLS[0]]
    profile = PROFILES["power"]
    radius, line_radius = profile.check_radius_m, min(profile.check_radius_m, profile.line_radius_m)
    saved = json.loads(SAVED.read_text(encoding="utf-8"))
    checked = [tuple(p) for p in saved["checked_points"]]
    cache = None
    seeded, missing = 0, set()
    for no_buffer, no_region in VARIANTS:
        graph, _, params, crs, lines = build_raw(no_buffer, no_region)
        if cache is None:
            cache = OsmCache(runner.osm_cache_path(lines))
        # positions of the dead ends exactly as the panel computes them (no network access)
        probe = runner.check_dead_ends_osm(graph, crs, profile, fetch=lambda q: [])
        for c in probe.checks:
            here = (c.lat, c.lon)
            key = point_key(profile.key, radius, line_radius, c.lat, c.lon)
            if not any(osm_check._dist_m(here, q) <= 1.0 for q in checked):
                if cache.get(key) is None:
                    missing.add((c.node_id, round(c.lat, 6), round(c.lon, 6)))
                continue
            near = [
                e
                for e in saved["elements"]
                if (pts := osm_check._element_points(e))
                and osm_check._dist_to_polyline_m(here, pts) <= radius
            ]
            cache.put(key, near, saved["overpass_server"], saved["queried_utc"][0], "")
            seeded += 1
        for _ in range(10 if live else 0):
            summary = runner.check_dead_ends_osm(
                graph, crs, profile, area_rings=params.boundary, cache=cache
            )
            if not summary.error:
                break
            print(f"Overpass: {summary.error} – ponawiam", file=sys.stderr)
    cache.save()
    print(
        f"{cache.path}: wpisów {len(cache.entries)}; z zapisu 26.10: {seeded} (z powtórzeniami); "
        f"poza zapisem 26.10{' (zapytane na żywo)' if live else ' (BRAK – uruchom z --live)'}: "
        f"{sorted(missing)}"
    )


if __name__ == "__main__":
    main()
