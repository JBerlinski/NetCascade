"""Capacity model for several values of α on the raw zachodniopomorskie network.

The network is built like in ``scripts/control_numbers.py``,
with the same function (``control_numbers.build_raw``): defaults of the "energia" profile (buffer
around source plants 0 m, snapping 150 m, boundary nodes on the border of the area) and
the OSM check read from the disk cache. Then, for every α (default 0.2, 0.5, 0.8):

* the failures of Morzyczyn and Dunowo, both ways of handling an overload (``remove`` – the
  connection is switched off, ``degrade`` – it is lengthened L/C times): connections switched off
  in waves 1, 2, …, stations cut off (and how many of them by the initial failure alone), flow
  efficiency E/E₀, connections with zero initial load switched off (``n_zero_load_off``), stop;
* the failure of every station separately (``remove``): in how many failures a cascade happened,
  all connections switched off by overload and how many of them had L(0) = 0 – the
  scale of the zero-capacity artefact for the chapter on limitations.

Usage (a Python with PyQGIS; Linux: ``QT_QPA_PLATFORM=offscreen``)::

    python scripts/capacity_alpha_analysis.py [alpha ...] > result.json

Prints JSON; takes about 3 minutes. Data © OpenStreetMap contributors, ODbL 1.0.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
FAILURES = ("Morzyczyn", "Dunowo")


def run_summary(graph, result) -> dict:
    """Waves, cut stations, E/E₀ and zero-load switch-offs of one capacity run."""
    from netcascade import runner

    m = result.final_metrics()
    waves = [len(s.failed_edges) for s in result.steps[1:]]
    return {
        "switched_off_in_waves": waves,
        "n_waves": result.n_steps,
        "stations_cut": len(runner.cut_station_names(graph, result)),
        "stations_cut_by_initial_failure": sum(
            1
            for n, s in result.node_state.items()
            if s.get("cut_step") == 0 and graph.nodes[n]["kind"] == "station"
        ),
        "connections_switched_off": sum(waves),
        "zero_load_switched_off": int(m.get("n_zero_load_off", 0)),
        "flow_efficiency_rel": round(m.get("flow_efficiency_rel", float("nan")), 3),
        "stop_reason": result.stop_reason,
    }


def main() -> None:
    """Command-line entry point."""
    from qgis.core import QgsApplication

    app = QgsApplication([], False)
    app.initQgis()
    from netcascade import runner
    from netcascade.core import cascade, osm_check
    from netcascade.core.osm_cache import OsmCache
    from netcascade.core.profiles import PROFILES

    from control_numbers import build_raw, offline

    alphas = [float(a) for a in sys.argv[1:]] or [0.2, 0.5, 0.8]
    profile = PROFILES["power"]
    graph, _, params, crs, lines = build_raw()
    summary = runner.check_dead_ends_osm(
        graph,
        crs,
        profile,
        fetch=offline,
        area_rings=params.boundary,
        cache=OsmCache(runner.osm_cache_path(lines)),
    )
    osm_check.apply_checks(graph, summary, params.boundary_as_source)
    flow = profile.flow
    origins, targets = cascade.flow_endpoints(graph, flow)
    intact = runner.simulate(graph, [], mode=cascade.MODE_CAPACITY, flow=flow)
    zero = [k for k, s in intact.edge_state.items() if s["zero_load"]]
    out = {
        "network": {
            "nodes": graph.number_of_nodes(),
            "connections": graph.number_of_edges(),
            "length_km": round(
                sum(d["length_m_sum"] for *_, d in graph.edges(data=True)) / 1000, 1
            ),
            "flow": flow,
            "origins": len(origins),
            "destinations": len(targets),
            "zero_load_connections": len(zero),
            "zero_load_km": round(sum(graph.edges[k]["length_m_sum"] for k in zero) / 1000, 1),
        },
        "failures": {},
        "every_station": {},
    }
    for name in FAILURES:
        node = next(n for n, d in graph.nodes(data=True) if name in (d.get("name") or ""))
        out["failures"][name] = {"node_id": node}
        for a in alphas:
            out["failures"][name][f"{a:g}"] = {
                way: run_summary(
                    graph,
                    runner.simulate(
                        graph, [node], mode=cascade.MODE_CAPACITY, alpha=a, overload=way, flow=flow
                    ),
                )
                for way in cascade.OVERLOAD_ACTIONS
            }
    pool = sorted(n for n, d in graph.nodes(data=True) if d["kind"] == "station")
    for a in alphas:
        with_cascade = with_zero = total = total_zero = 0
        for n in pool:
            res = runner.simulate(graph, [n], mode=cascade.MODE_CAPACITY, alpha=a, flow=flow)
            off = [
                k for k, s in res.edge_state.items() if s["failed"] and (s["failed_step"] or 0) >= 1
            ]
            zero_off = [k for k in off if res.edge_state[k]["zero_load"]]
            with_cascade += bool(off)
            with_zero += bool(zero_off)
            total += len(off)
            total_zero += len(zero_off)
        out["every_station"][f"{a:g}"] = {
            "failures": len(pool),
            "with_cascade": with_cascade,
            "with_zero_load_switched_off": with_zero,
            "switched_off_by_overload": total,
            "zero_load_switched_off": total_zero,
            "share_zero_load": round(total_zero / total, 3) if total else None,
        }
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
