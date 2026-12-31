"""Control numbers of the network and of its failures, computed from the saved OSM check.

The OSM check is not asked live: it reads the disk cache of the plugin next to the data file
(``data/osm/zachodniopomorskie_power_raw_osm_check_cache.json``), seeded from the saved
run of 26.10.2026 (``…_osm_check.json``) by ``scripts/seed_osm_cache.py``; Overpass is
never called (a dead end missing from the cache would stop the script with an error). So the
numbers do not depend on the state of OpenStreetMap or on a busy Overpass server.

Steps (the same functions the panel calls): read the layers, the plant outlines (``plant_areas``)
and the area polygon (``region``) → ``runner.build`` (snapping tolerance and buffer
around source plants of the "energia" profile; boundary nodes on the border of the area)
→ betweenness of the intact network → failures of Morzyczyn and Dunowo (cut stations,
betweenness gains and closeness drops before → after) and the failure of every station
separately (sum of cut stations) → OSM check from the cache → ``osm_check.apply_checks`` → the
same failures again. ``--no-buffer`` builds without step 0,
``--no-region`` without the area polygon (fallback: 4 % strip along the data rectangle).

Usage (a Python with PyQGIS; Linux: ``QT_QPA_PLATFORM=offscreen``)::

    python scripts/control_numbers.py [--no-buffer] [--no-region] > control_numbers.json

Prints JSON. Data © OpenStreetMap contributors, ODbL 1.0.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
GPKG = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw.gpkg"
OSM_ANSWERS = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw_osm_check.json"
FAILURES = ("Morzyczyn", "Dunowo")


def build_raw(no_buffer: bool = False, no_region: bool = False):
    """Build the raw zachodniopomorskie network like the panel with the default "energia" settings.

    Returns (graph, report, params, crs, lines layer). Needs a running ``QgsApplication``.
    """
    from netcascade import runner
    from netcascade.core.builder import BuildParams
    from netcascade.core.profiles import PROFILES
    from qgis.core import QgsCoordinateReferenceSystem, QgsVectorLayer

    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    stations = QgsVectorLayer(f"{GPKG}|layername=nodes", "nodes", "ogr")
    lines = QgsVectorLayer(f"{GPKG}|layername=edges", "edges", "ogr")
    areas = QgsVectorLayer(f"{GPKG}|layername=plant_areas", "plant_areas", "ogr")
    region = None if no_region else runner.region_layer_of(lines)
    profile = PROFILES["power"]
    params = BuildParams(
        snap_tolerance_m=profile.snap_tolerance_m,
        source_buffer_m=None if no_buffer else profile.source_buffer_m,
        boundary=runner.read_area(region, crs) if region is not None else None,
    )
    station_recs = runner.read_stations(stations, runner.pick_role_field(stations), crs)
    runner.attach_outlines(station_recs, areas, crs)
    graph, report = runner.build(runner.read_lines(lines, crs), station_recs, params)
    return graph, report, params, crs, lines


def offline(query: str) -> list:
    """Stand-in for Overpass: control numbers must come from the cache only."""
    raise RuntimeError("dead end missing from the cache – run scripts/seed_osm_cache.py --live")


def all_single_failures(graph) -> dict:
    """Failure of every station separately (topological model): stations cut, summed and per station.

    "Cut" = supplied before the failure and not after (``cut_station_names``; stations without a
    source already before the failure are not counted).
    """
    from netcascade import runner

    per = {}  # by node id: two stations can share a name
    for n, d in graph.nodes(data=True):
        if d["kind"] != "station":
            continue
        per[n] = len(runner.cut_station_names(graph, runner.simulate(graph, [n])))
    top = sorted(per.items(), key=lambda kv: (-kv[1], kv[0]))
    return {
        "stations": len(per),
        "sum_cut": sum(per.values()),
        "top": [(n, graph.nodes[n].get("name") or n, k) for n, k in top[:12]],
    }


def network_numbers(graph) -> dict:
    """Count nodes by kind, sources, connections, components and length of ``graph``."""
    import networkx as nx

    nodes = list(graph.nodes(data=True))
    comps = sorted((len(c) for c in nx.connected_components(graph)), reverse=True)
    return {
        "stations": sum(1 for _, d in nodes if d["kind"] == "station"),
        "unnamed_stations": sum(
            1 for _, d in nodes if d["kind"] == "station" and d.get("origin") == "line_end"
        ),
        "boundary": sum(1 for _, d in nodes if d["kind"] == "boundary"),
        "junctions": sum(1 for _, d in nodes if d["kind"] == "junction"),
        "sources": sum(1 for _, d in nodes if d["role"] == "source"),
        "source_stations": sorted(
            d.get("name") or n for n, d in nodes if d["role"] == "source" and d["kind"] == "station"
        ),
        "connections": graph.number_of_edges(),
        "components": comps,
        "length_km": round(sum(d["length_m_sum"] for *_, d in graph.edges(data=True)) / 1000, 1),
    }


def failure_numbers(graph, name: str) -> dict:
    """Simulate the failure of the station whose name contains ``name`` (topological model)."""
    from netcascade import runner, runner_utils
    from netcascade.core.cascade import node_state_code

    node = next(n for n, d in graph.nodes(data=True) if name in (d.get("name") or ""))
    result = runner.simulate(graph, [node])
    m = result.final_metrics()
    after = runner.failure_centrality(graph, result)
    # the same list as the log "Trasy przejmują" and the chart: stations only
    gains = [
        (graph.nodes[k].get("name") or k, round(b, 3), round(a, 3))
        for k, b, a in runner_utils.top_changes(graph, after, 10)
    ]
    return {
        "node_id": node,
        "degree": graph.degree(node),
        "bc_before": round(graph.nodes[node]["bc"], 3),
        "stations_cut": len(runner.cut_station_names(graph, result)),
        "nodes_cut": int(m["n_nodes_cut"]),
        "components_after": int(m["n_components"]),
        "S": round(m["S"], 3),
        "nosource_before": sum(
            1 for st in result.node_state.values() if node_state_code(st) == "nosource"
        ),
        "named_station_gains": gains[:3],
        "station_gains_top10": len(gains),
        "named_station_closeness_drops": closeness_drops(graph, after)[:3],
        "stations_with_lower_closeness": len(closeness_drops(graph, after)),
    }


def closeness_drops(graph, after) -> list[tuple[str, float, float]]:
    """Named stations whose closeness fell after the failure, largest drop first (1/km, 4 decimals).

    Ties (same drop at 4 decimals): alphabetically by name.
    """
    from netcascade import runner_utils

    rows = []
    for n, c in after.closeness.items():
        d = graph.nodes[n]
        b = d.get("closeness")
        if d["kind"] == "station" and d.get("name") and b is not None and c < b - 1e-12:
            rows.append((d["name"], round(b, 4), round(c, 4)))
    # ties (same drop to 4 decimals, as printed): alphabetically by name
    return sorted(rows, key=lambda r: (round(r[2] - r[1], 4), runner_utils.polish_key(r[0])))


def main() -> None:
    """Command-line entry point."""
    from qgis.core import QgsApplication

    no_buffer = "--no-buffer" in sys.argv[1:]
    no_region = "--no-region" in sys.argv[1:]
    app = QgsApplication([], False)
    app.initQgis()
    from netcascade import runner
    from netcascade.core import osm_check
    from netcascade.core.osm_cache import OsmCache
    from netcascade.core.profiles import PROFILES

    graph, report, params, crs, lines = build_raw(no_buffer, no_region)
    profile = PROFILES["power"]
    runner.annotate_centrality(graph)
    out = {
        "snap_tolerance_m": params.snap_tolerance_m,
        "source_buffer_m": params.source_buffer_m,
        "boundary_rule": report.boundary_rule,
        "boundary_tolerance_m": report.boundary_tolerance_m,
        "absorbed": [(a["source_id"], a["station_id"], a["in_outline"]) for a in report.absorbed],
        "build": {
            "lines_used": report.n_lines_used,
            "lines": report.n_lines,
            "lines_same_node": report.n_lines_same_node,
            "stations_matched": report.n_stations_matched,
            "stations_in_layer": report.n_stations,
            "ends_snapped": report.n_line_ends_snapped,
            "gaps_patched": report.n_gaps_patched,
            "t_joins": report.n_t_joins,
            "ends_on_boundary": report.n_ends_on_boundary,
            "stationless_dropped": [
                report.n_stationless_components,
                report.n_stationless_nodes,
                round(report.stationless_length_km, 2),
            ],
            **network_numbers(graph),
        },
        "failures_before_osm_check": {n: failure_numbers(graph, n) for n in FAILURES},
        "all_single_failures_before_osm_check": all_single_failures(graph),
    }
    cache = OsmCache(runner.osm_cache_path(lines))
    summary = runner.check_dead_ends_osm(
        graph, crs, profile, fetch=offline, area_rings=params.boundary, cache=cache
    )
    if summary.n_queried or summary.error:
        raise SystemExit(f"OSM check not fully in the cache: {summary.error}")
    changed = osm_check.apply_checks(graph, summary, params.boundary_as_source)
    runner.annotate_centrality(graph)
    out["osm_check"] = {
        "cache": cache.path.name,
        "answer_dates": sorted(summary.cache_dates),
        "dead_ends": len(summary.checks),
        "verdicts": {v: summary.count(v) for v in sorted({c.verdict for c in summary.checks})},
        "nodes_changed": changed,
        "boundary_without_leaving_line": [
            c.node_id for c in summary.checks if c.on_area_boundary and not c.line_leaves_extent
        ],
        "stationless_dropped": [
            summary.n_stationless_components,
            summary.n_stationless_nodes,
            round(summary.stationless_length_km, 2),
        ],
        "after": network_numbers(graph),
    }
    out["failures_after_osm_check"] = {n: failure_numbers(graph, n) for n in FAILURES}
    out["all_single_failures_after_osm_check"] = all_single_failures(graph)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
