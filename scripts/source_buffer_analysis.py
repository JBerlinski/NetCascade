"""Sensitivity of the network build to the radius of the buffer around source plants.

For every radius x the network is built from ``data/osm/zachodniopomorskie_power_raw.gpkg``
(snapping 150 m, outlines from layer ``plant_areas``) and the OSM check is replayed from the
saved Overpass answers (``data/osm/zachodniopomorskie_power_raw_osm_check.json``). Reported per x:
source plants in the graph, absorbed objects (network substations outside the plant area are
flagged), lines in the graph, matched stations, unnamed stations before and after the OSM check,
components. Failures are *not* computed here: the radius is chosen on build metrics only.

The saved OSM check covers the dead ends it was run for (``runs[].points``). A dead end that is
not within 1 m of a checked point is *missing*; ``--fetch-missing`` asks Overpass for the
missing points (live, batches of 10, retried) and adds the answers to the saved file as a new run.

Usage (a Python with PyQGIS; Linux: ``QT_QPA_PLATFORM=offscreen``)::

    python scripts/source_buffer_analysis.py [--fetch-missing] [--out result.json] [--figure base]

``--figure base`` writes ``base.png`` and ``base.svg`` (grayscale: number of source plants and
of absorbed objects against x). Data © OpenStreetMap contributors, ODbL 1.0.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
GPKG = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw.gpkg"
OSM_ANSWERS = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw_osm_check.json"
RADII = (0, 25, 50, 100, 150, 250, 500)
SNAP_M = 150.0
SERVER = "https://maps.mail.ru/osm/tools/overpass/api/interpreter"


def build(x: float | None):
    """Build the network for buffer radius ``x`` (``None`` = step 0 off)."""
    from netcascade import runner
    from netcascade.core.builder import BuildParams
    from qgis.core import QgsCoordinateReferenceSystem, QgsVectorLayer

    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    st = QgsVectorLayer(f"{GPKG}|layername=nodes", "nodes", "ogr")
    ln = QgsVectorLayer(f"{GPKG}|layername=edges", "edges", "ogr")
    areas = QgsVectorLayer(f"{GPKG}|layername=plant_areas", "plant_areas", "ogr")
    stations = runner.read_stations(st, "role", crs)
    runner.attach_outlines(stations, areas, crs)
    params = BuildParams(snap_tolerance_m=SNAP_M, source_buffer_m=x)
    graph, report = runner.build(runner.read_lines(ln, crs), stations, params)
    return graph, report, stations, crs


def dead_end_points(graph, crs) -> list[tuple[float, float]]:
    """(lat, lon) of every dead end the OSM check would ask about (no network access)."""
    from netcascade import runner
    from netcascade.core.profiles import PROFILES

    summary = runner.check_dead_ends_osm(graph, crs, PROFILES["power"], fetch=lambda q: [])
    return [(c.lat, c.lon) for c in summary.checks]


def missing(points, checked) -> list[tuple[float, float]]:
    """Points farther than 1 m from every checked point."""
    from netcascade.core.osm_check import _dist_m

    return [p for p in points if not any(_dist_m(p, q) <= 1.0 for q in checked)]


def plants_in_graph(graph, stations) -> list[str]:
    """Names of the source plants that are source nodes of ``graph``."""
    return sorted(
        s.name or s.id
        for s in stations
        if s.is_source and s.id in graph and graph.nodes[s.id]["role"] == "source"
    )


def network_numbers(graph) -> dict:
    """Unnamed stations, components and sources of ``graph``."""
    import networkx as nx

    nodes = list(graph.nodes(data=True))
    return {
        "unnamed_stations": sum(
            1 for _, d in nodes if d["kind"] == "station" and d.get("origin") == "line_end"
        ),
        "components": nx.number_connected_components(graph),
        "sources": sum(1 for _, d in nodes if d["role"] == "source"),
    }


def analyse(x: float | None, saved: dict) -> dict:
    """Build for ``x``, replay the saved OSM check and collect the build metrics."""
    from netcascade import runner
    from netcascade.core import osm_check
    from netcascade.core.profiles import PROFILES

    graph, report, stations, crs = build(x)
    checked = [tuple(p) for run in saved["runs"] for p in run["points"]]
    points = dead_end_points(graph, crs)
    row = {
        "x_m": x,
        "source_plants": plants_in_graph(graph, stations),
        "absorbed": report.absorbed,
        "network_stations_outside_plant_area": [
            a for a in report.absorbed if a["power"] == "substation" and not a["in_outline"]
        ],
        "lines_used": report.n_lines_used,
        "stations_matched": report.n_stations_matched,
        "before_osm_check": network_numbers(graph),
        "dead_ends": len(points),
        "dead_ends_missing_in_saved_check": len(missing(points, checked)),
    }
    if row["dead_ends_missing_in_saved_check"] == 0:
        summary = runner.check_dead_ends_osm(
            graph, crs, PROFILES["power"], fetch=lambda q: saved["elements"]
        )
        osm_check.apply_checks(graph, summary, True)
        row["after_osm_check"] = {
            **network_numbers(graph),
            "source_plants": plants_in_graph(graph, stations),
            "unknown_verdicts": summary.count(osm_check.VERDICT_UNKNOWN),
        }
    return row, points


def fetch_missing(saved: dict, todo: list[tuple[float, float]]) -> dict:
    """Ask Overpass (live) about ``todo`` and add the answers to ``saved`` as a new run."""
    from netcascade.core import osm_check
    from netcascade.core.profiles import PROFILES

    profile = PROFILES["power"]
    elements = {(e["type"], e["id"]): e for e in saved["elements"]}
    failed = 0
    started = datetime.now(UTC).isoformat(timespec="seconds")
    for i in range(0, len(todo), 10):
        query = osm_check.build_query(todo[i : i + 10], profile, profile.check_radius_m)
        for _ in range(30):
            try:
                req = osm_check.urllib.request.Request(
                    SERVER,
                    data=("data=" + osm_check.urllib.parse.quote(query)).encode(),
                    headers={"User-Agent": "NetCascade (QGIS plugin, student thesis)"},
                )
                with osm_check.urllib.request.urlopen(req, timeout=120) as resp:
                    got = json.load(resp).get("elements", [])
                break
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"Overpass: błąd ({exc}), ponawiam", file=sys.stderr)
                time.sleep(15)
        else:
            raise RuntimeError("Overpass nie odpowiedział 30 razy z rzędu")
        for e in got:
            elements[(e["type"], e["id"])] = e
        print(f"paczka {i // 10 + 1}: {len(got)} obiektów", file=sys.stderr)
    saved["runs"].append(
        {
            "queried_utc": [started, datetime.now(UTC).isoformat(timespec="seconds")],
            "overpass_server": SERVER,
            "batch": 10,
            "failed_requests": failed,
            "reason": "dead ends of the graph with the source buffer not covered "
            "by the earlier runs",
            "points": [list(p) for p in todo],
        }
    )
    saved["elements"] = sorted(elements.values(), key=lambda e: (e["type"], e["id"]))
    return saved


def figure(rows: list[dict], base: Path) -> None:
    """Grayscale chart: source plants in the graph and absorbed objects against x."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.ticker
    from matplotlib.figure import Figure

    xs = [r["x_m"] for r in rows]
    fig = Figure(figsize=(6.4, 3.6))
    ax = fig.add_subplot(111)
    ax.plot(
        xs,
        [len(r["source_plants"]) for r in rows],
        "-o",
        color="#1a1a1a",
        label="elektrownie-źródła w grafie",
    )
    ax.plot(
        xs,
        [len(r["absorbed"]) for r in rows],
        "--s",
        color="#737373",
        label="wchłonięte obiekty (wszystkie)",
    )
    ax.plot(
        xs,
        [len(r["network_stations_outside_plant_area"]) for r in rows],
        ":^",
        color="#a3a3a3",
        label="w tym stacje sieciowe spoza terenu elektrowni",
    )
    ax.set_xscale("symlog", linthresh=25)
    ax.set_xticks(xs, [str(x) for x in xs])
    ax.xaxis.set_minor_locator(matplotlib.ticker.NullLocator())
    ax.set_xlabel("promień bufora wokół elektrowni-źródła x [m]")
    ax.set_ylabel("liczba [szt.]")
    ax.set_ylim(bottom=0)
    ax.grid(axis="y", color="#d9d9d9", lw=0.6)
    ax.legend(fontsize=7, frameon=False, loc="upper left")
    ax.set_title("Wrażliwość budowy sieci na promień bufora źródeł")
    fig.tight_layout()
    for ext in ("png", "svg"):
        fig.savefig(f"{base}.{ext}", dpi=300)


def main() -> None:
    """Command-line entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fetch-missing", action="store_true")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--figure", type=Path)
    args = ap.parse_args()

    from qgis.core import QgsApplication

    app = QgsApplication([], False)
    app.initQgis()
    saved = json.loads(OSM_ANSWERS.read_text(encoding="utf-8"))
    if "runs" not in saved:  # file of the first run (2026-10-26): record its points
        graph, _, _, crs = build(None)
        saved["runs"] = [
            {
                "queried_utc": saved["queried_utc"],
                "overpass_server": saved["overpass_server"],
                "batch": saved["batch"],
                "failed_requests": saved["failed_requests_in_this_run"],
                "reason": "all dead ends of the graph without the source buffer",
                "points": [list(p) for p in dead_end_points(graph, crs)],
            }
        ]
    rows = []
    todo: list[tuple[float, float]] = []
    for x in RADII:
        row, points = analyse(x, saved)
        rows.append(row)
        checked = [tuple(p) for run in saved["runs"] for p in run["points"]] + todo
        todo += missing(points, checked)
    if todo and args.fetch_missing:
        saved = fetch_missing(saved, todo)
        OSM_ANSWERS.write_text(
            json.dumps(saved, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
        )
        rows = [analyse(x, saved)[0] for x in RADII]
    result = {
        "snap_tolerance_m": SNAP_M,
        "radii_m": list(RADII),
        "missing_points": len(todo),
        "rows": rows,
    }
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text)
    if args.figure:
        figure(rows, args.figure)


if __name__ == "__main__":
    main()
