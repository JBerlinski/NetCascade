"""Failure engine (``core/cascade.py``) and metrics (``core/metrics.py``) on small graphs.

Graphs are built directly by ``_graph`` / ``_flow_graph`` with the same node and edge
attributes as ``builder.build_network`` (1 km connections unless given).

* topological model: star without its centre (components, S, efficiency), a bridge with the
  supply rule (who is cut, ``cut_nodes``), the rule switched off when there are no sources;
  ``Result.supply_status`` – active / off / no sources, said in the log and metadata;
* capacity model: hand-computed loads on a square fed from a source, a leaf station
  carrying flow, ``degrade`` settling, ``remove`` vs ``degrade`` on reserve routes with
  L(0) = 0 (oscillation), ``zero_load_counts`` – L(0) = 0 counted on the network
  before the failure, the initial failure's own included, all-pairs flow with
  sampling and flow validation;
* global efficiency of a triangle and a path; ``random_stations``.

Run: ``uv run pytest`` (no QGIS needed; also in CI, job "lint + core tests").
"""

import networkx as nx
import pytest
from netcascade.core.cascade import (
    FLOW_SOURCES_TO_STATIONS,
    MODE_CAPACITY,
    MODE_TOPOLOGICAL,
    OVERLOAD_DEGRADE,
    STOP_NO_NEW_FAILURES,
    STOP_OSCILLATION,
    SUPPLY_ACTIVE,
    SUPPLY_NO_SOURCES,
    SUPPLY_OFF,
    Scenario,
    compute_energized,
    node_state_at,
    random_stations,
    run_cascade,
    supply_rule_status,
    zero_load_counts,
)
from netcascade.core.metrics import global_efficiency


def _graph(edges, sources=()):
    """Graph from (u, v) pairs or (u, v, km) triples (default 1 km), attributes as from the builder."""
    g = nx.Graph()
    for i, n in enumerate(sorted({n for e in edges for n in e[:2]})):
        g.add_node(n, x=float(i), y=0.0, role="source" if n in sources else "transit", name="")
    for u, v, *km in edges:
        m = (km[0] if km else 1) * 1000.0
        g.add_edge(u, v, length_m=m, length_m_sum=m, weight=m)
    return g


def test_star_without_center():
    g = _graph([("c", f"l{i}") for i in range(5)])
    r = run_cascade(g, Scenario(MODE_TOPOLOGICAL, ["c"], supply_rule=False))
    m = r.final_metrics()
    assert m["n_components"] == 5 and m["S"] == pytest.approx(1 / 6)
    assert m["efficiency_hop_rel"] == 0.0 and m["n_edges_failed"] == 5
    assert r.stop_reason == "collapse"


def test_bridge_and_supply_rule():
    g = _graph(
        [("a", "b"), ("b", "c"), ("a", "c"), ("c", "d"), ("d", "e"), ("e", "f"), ("d", "f")],
        sources=["a"],
    )
    r = run_cascade(g, Scenario(MODE_TOPOLOGICAL, initial_edges=[("c", "d")]))
    m = r.final_metrics()
    assert m["n_components"] == 2 and m["S"] == pytest.approx(0.5)
    assert m["n_nodes_cut"] == 3 and r.steps[0].cut_nodes == ["d", "e", "f"]
    assert r.node_state["e"]["energized"] is False and r.node_state["e"]["failed"] is False
    assert r.n_steps == 0


def test_supply_rule_without_sources_is_inactive():
    g = _graph([("a", "b"), ("b", "c")])
    assert all(compute_energized(g, True).values())


def test_supply_status_says_when_nobody_can_be_cut():
    # rule unticked by accident -> "0 cut" at 13 components, which looks like a resilient
    # network. The result carries why nobody is counted as cut.
    edges = [("a", "b"), ("b", "c"), ("c", "d")]
    fed = _graph(edges, sources=["a"])
    on = run_cascade(fed, Scenario(MODE_TOPOLOGICAL, ["b"]))
    assert on.supply_status == SUPPLY_ACTIVE and on.final_metrics()["n_nodes_cut"] == 2
    off = run_cascade(fed, Scenario(MODE_TOPOLOGICAL, ["b"], supply_rule=False))
    assert off.supply_status == SUPPLY_OFF
    assert off.final_metrics()["n_nodes_cut"] == 0 and off.final_metrics()["n_components"] == 2
    bare = run_cascade(_graph(edges), Scenario(MODE_TOPOLOGICAL, ["b"]))
    assert bare.supply_status == SUPPLY_NO_SOURCES and bare.final_metrics()["n_nodes_cut"] == 0
    assert supply_rule_status(fed, False) == SUPPLY_OFF  # off wins over "no sources"
    assert supply_rule_status(_graph(edges), False) == SUPPLY_OFF


def _flow_graph(edges, sources, stations):
    """Graph from (u, v, km) triples; ``kind`` = station for the given stations, else junction."""
    g = _graph(edges, sources)
    for n in g.nodes:
        g.nodes[n]["kind"] = "station" if n in stations or n in sources else "junction"
    return g


SQUARE = [("S", "a", 1), ("a", "b", 1), ("S", "c", 1), ("c", "b", 1)]


def test_capacity_flow_from_sources_hand_example():
    # S feeds stations a, b, c; b gets two equally short routes (half the flow on each).
    g = _flow_graph(SQUARE, ["S"], ["a", "b", "c"])
    sc = Scenario(MODE_CAPACITY, ["a"], alpha=0.0, flow=FLOW_SOURCES_TO_STATIONS)
    r = run_cascade(g, sc)
    e = r.edge_state
    assert e[("S", "c")]["load_0"] == pytest.approx(3 * e[("b", "c")]["load_0"])  # 1.5 vs 0.5 paths
    # after a fails S-c carries S->c and S->b, c-b carries S->b: both above capacity at alpha = 0
    assert r.steps[0].overloaded_edges == [("S", "c"), ("b", "c")]
    assert r.steps[1].failed_edges == [("S", "c"), ("b", "c")]
    assert e[("S", "c")]["failed_step"] == 1
    assert r.node_state["b"]["cut_step"] == 1 and r.node_state["c"]["cut_step"] == 1
    assert (
        node_state_at(r.node_state["b"], 0) == "ok" and node_state_at(r.node_state["b"], 1) == "cut"
    )
    # alpha = 1: S-c capacity 1.5 x 1.5 paths >= 2 paths, c-b 2 x 0.5 >= 1: no wave
    r1 = run_cascade(g, Scenario(MODE_CAPACITY, ["a"], alpha=1.0, flow=FLOW_SOURCES_TO_STATIONS))
    assert r1.n_steps == 0 and r1.final_metrics()["n_overloaded"] == 0


def test_capacity_leaf_station_carries_flow():
    g = _flow_graph([("S", "x", 1), ("x", "leaf", 1), ("x", "y", 1)], ["S"], ["leaf", "y"])
    r = run_cascade(g, Scenario(MODE_CAPACITY, [], flow=FLOW_SOURCES_TO_STATIONS))
    assert r.edge_state[("leaf", "x")]["load_0"] > 0
    assert r.n_steps == 0 and r.final_metrics()["n_edges_failed"] == 0


def test_capacity_degrade_keeps_lines_and_settles():
    g = _flow_graph(SQUARE, ["S"], ["a", "b", "c"])
    sc = Scenario(
        MODE_CAPACITY, ["a"], alpha=0.0, flow=FLOW_SOURCES_TO_STATIONS, overload=OVERLOAD_DEGRADE
    )
    r = run_cascade(g, sc)
    # no detour exists: lengths grow, loads stay, the network settles after one wave
    assert r.n_steps == 1 and r.stop_reason == STOP_NO_NEW_FAILURES
    m = r.final_metrics()
    assert m["n_edges_failed"] == 2 and m["n_degraded"] == 2  # only a's own lines are off
    assert r.node_state["b"]["cut_step"] is None
    assert m["flow_efficiency_rel"] < r.steps[0].metrics["flow_efficiency_rel"]
    assert r.edge_state[("b", "c")]["degrade_factor"] == pytest.approx(2.0)


def test_capacity_remove_vs_degrade_on_unused_routes():
    # main route via a, reserve routes via c (2.4 km) and b (3 km): reserves carry nothing, C = 0
    edges = [
        ("S", "a", 1),
        ("a", "t", 1),
        ("S", "c", 1.2),
        ("c", "t", 1.2),
        ("S", "b", 1.5),
        ("b", "t", 1.5),
    ]
    g = _flow_graph(edges, ["S"], ["t"])
    rem = run_cascade(g, Scenario(MODE_CAPACITY, ["a"], alpha=0.5, flow=FLOW_SOURCES_TO_STATIONS))
    assert [s.failed_edges for s in rem.steps[1:]] == [
        [("S", "c"), ("c", "t")],
        [("S", "b"), ("b", "t")],
    ]
    assert rem.node_state["t"]["cut_step"] == 2
    assert rem.edge_state[("S", "c")]["zero_load"] is True
    assert rem.edge_state[("S", "a")]["zero_load"] is False
    assert rem.final_metrics()["n_zero_load_off"] == 4
    # L(0) = 0 counted on the network before the failure (4 of 6 connections)
    assert zero_load_counts(rem) == {
        "connections": 6,
        "zero_load": 4,
        "zero_load_initial": 0,
        "zero_load_off": 4,
    }
    # failure of the reserve junction c: two of the four go with the initial failure; the count
    # of the network before the failure stays 4 (the old log printed 4 - 2 = 2, Dunowo 43 vs 45)
    res = run_cascade(g, Scenario(MODE_CAPACITY, ["c"], alpha=0.5, flow=FLOW_SOURCES_TO_STATIONS))
    assert zero_load_counts(res) == {
        "connections": 6,
        "zero_load": 4,
        "zero_load_initial": 2,
        "zero_load_off": 0,
    }
    deg = run_cascade(
        g,
        Scenario(
            MODE_CAPACITY,
            ["a"],
            alpha=0.5,
            flow=FLOW_SOURCES_TO_STATIONS,
            overload=OVERLOAD_DEGRADE,
        ),
    )
    assert deg.stop_reason == STOP_OSCILLATION  # the flow jumps between the two reserves
    assert deg.node_state["t"]["cut_step"] is None


def test_capacity_all_pairs_and_flow_validation():
    g = nx.relabel_nodes(nx.barabasi_albert_graph(40, 2, seed=3), str)
    nx.set_edge_attributes(g, 1000.0, "length_m")
    nx.set_edge_attributes(g, 1000.0, "length_m_sum")
    nx.set_edge_attributes(g, 1000.0, "weight")
    nx.set_node_attributes(g, "transit", "role")
    r = run_cascade(g, Scenario(MODE_CAPACITY, ["0"], alpha=0.1, supply_rule=False, sample_k=10))
    rows = r.steps_table()
    assert rows[0]["step"] == 0 and "max_load_ratio" in rows[0] and "n_overloaded_edges" in rows[0]
    assert r.approximate is True
    big = run_cascade(g, Scenario(MODE_CAPACITY, ["0"], alpha=50.0, supply_rule=False))
    assert big.n_steps == 0
    none = run_cascade(g, Scenario(MODE_CAPACITY, [], alpha=0.0, supply_rule=False))
    assert none.n_steps == 0 and none.final_metrics()["S"] == 1.0
    with pytest.raises(ValueError):
        run_cascade(g, Scenario(MODE_CAPACITY, ["0"], flow=FLOW_SOURCES_TO_STATIONS))


def test_global_efficiency_values():
    g = _graph([("a", "b"), ("b", "c"), ("a", "c")])
    assert global_efficiency(g) == pytest.approx(1.0)
    p = _graph([("a", "b"), ("b", "c")])
    assert global_efficiency(p) == pytest.approx((1 + 1 + 0.5) / 3)


def test_random_stations_only_supplied_stations():
    g = _graph([("s", "a"), ("a", "b"), ("b", "c"), ("x", "y")], sources=("s",))
    for n in g.nodes:
        g.nodes[n]["kind"] = "junction" if n == "a" else "station"
    picked, pool = random_stations(g, 10, seed=3)
    assert pool == 3 and picked == ["b", "c", "s"]  # no junction, no x/y (fragment without source)
    one, _ = random_stations(g, 1, seed=3)
    assert one == random_stations(g, 1, seed=3)[0] and len(one) == 1
    assert random_stations(g, 0, seed=3)[0] == []


def test_wave_seconds_counts_flow_origins():
    """Estimate of one capacity wave = flow origins x graph size."""
    from netcascade.core.cascade import SECONDS_PER_ORIGIN_ELEMENT, wave_seconds

    g = nx.path_graph(["a", "b", "c", "d"])
    for n in g.nodes:
        g.nodes[n]["kind"] = "junction"
    g.nodes["a"]["kind"] = g.nodes["d"]["kind"] = "station"
    origins, sec = wave_seconds(g, "stations")
    assert origins == 2 and sec == pytest.approx(2 * (4 + 3) * SECONDS_PER_ORIGIN_ELEMENT)
    assert wave_seconds(g, "all_pairs")[0] == 4
    g.nodes["d"]["kind"] = "junction"
    with pytest.raises(ValueError):
        wave_seconds(g, "stations")  # one station: the run itself reports it
