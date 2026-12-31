"""Junction merge of the road network: Rondo Daszyńskiego and the whole voivodeship.

For every tolerance x of step 7b of the builder (``BuildParams.junction_merge_m``) the road
network ``data/osm/mazowieckie_roads.gpkg`` is built with the other defaults of the "drogi"
profile (snapping 200 m) and reported: nodes, connections, components, sources, merged groups
(the largest by number of nodes and by extent), connections inside the groups, and the node(s)
of Rondo Daszyńskiego (the four nodes of its ring in the data: N002082, N002083, N012325,
N012326). ``x = off`` is the state without step 7b. Criterion for the default, fixed before the
calculation: the smallest x at which the ring of Rondo Daszyńskiego is one node.

Usage (a Python with PyQGIS; Linux: ``QT_QPA_PLATFORM=offscreen``)::

    python scripts/junction_merge_analysis.py [x ...] > result.json

Prints JSON. Data © OpenStreetMap contributors, ODbL 1.0.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
GPKG = ROOT / "data" / "osm" / "mazowieckie_roads.gpkg"
RONDO = ("N002082", "N002083", "N012325", "N012326")


def numbers(graph, report, seconds: float) -> dict:
    """Network size, merged groups and the nodes of Rondo Daszyńskiego after one build."""
    import networkx as nx

    groups = [
        (n, [n] + d["merged"].split("; ")) for n, d in graph.nodes(data=True) if d.get("merged")
    ]
    rondo = sorted(
        {n for n, members in groups if set(RONDO) & set(members)} | set(RONDO) & set(graph)
    )
    return {
        "nodes": graph.number_of_nodes(),
        "connections": graph.number_of_edges(),
        "components": nx.number_connected_components(graph),
        "sources": sum(1 for _, d in graph.nodes(data=True) if d["role"] == "source"),
        "merge_groups": report.n_merge_groups,
        "nodes_merged": report.n_nodes_merged,
        "largest_group_nodes": max((len(m) for _, m in groups), default=0),
        "connections_inside": report.n_connections_inside_merged,
        "length_inside_km": round(report.merged_length_km, 1),
        "rondo_nodes": rondo,
        "seconds": round(seconds, 1),
    }


def main() -> None:
    """Command-line entry point."""
    from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsVectorLayer

    app = QgsApplication([], False)
    app.initQgis()
    from netcascade import runner
    from netcascade.core.builder import BuildParams
    from netcascade.core.profiles import PROFILES

    tolerances = [float(a) for a in sys.argv[1:]] or [20.0, 30.0, 40.0, 50.0, 60.0, 80.0, 100.0]
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    stations = QgsVectorLayer(f"{GPKG}|layername=nodes", "nodes", "ogr")
    lines = QgsVectorLayer(f"{GPKG}|layername=edges", "edges", "ogr")
    station_recs = runner.read_stations(stations, runner.pick_role_field(stations), crs)
    line_recs = runner.read_lines(lines, crs)
    profile = PROFILES["road"]
    out = {"profile_default_m": profile.junction_merge_m, "runs": {}}
    for x in [None, *tolerances]:
        t0 = time.time()
        params = BuildParams(snap_tolerance_m=profile.snap_tolerance_m, junction_merge_m=x)
        graph, report = runner.build(line_recs, station_recs, params)
        out["runs"]["off" if x is None else f"{x:g}"] = numbers(graph, report, time.time() - t0)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
