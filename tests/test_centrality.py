"""Centrality (``core/centrality.py``) on hand-made graphs with known answers.

Paths, rings and squares where betweenness / closeness can be computed by hand: the middle
of a path, length weighting, components computed separately, sampling of large graphs,
normalisation after a failure by the intact pair count, closeness in a cut-off
fragment, ``runner_utils.top_changes`` / ``top_closeness_drops`` and their tie rule
(equal change → alphabetically by station name), stations only in those lists and on
the chart "Kto przejmuje trasy".

Run: ``uv run pytest`` (no QGIS needed; also in CI, job "lint + core tests").
"""

from types import SimpleNamespace

import networkx as nx
from netcascade.core.centrality import compute_centrality
from netcascade.runner_utils import polish_key, top_changes, top_closeness_drops


def _path(n=5, length=100.0):
    g = nx.path_graph([f"n{i}" for i in range(n)])
    nx.set_edge_attributes(g, length, "weight")
    return g


def test_middle_of_a_path_has_the_highest_betweenness():
    c = compute_centrality(_path())
    assert c.betweenness["n2"] == max(c.betweenness.values())
    assert c.betweenness["n0"] == 0.0 and c.betweenness["n4"] == 0.0
    # normalised: in a 5-node path the centre lies on 4 of the 6 pairs that avoid it
    assert abs(c.betweenness["n2"] - 4 / 6) < 1e-9
    assert c.degree["n2"] == 2 and not c.approximate


def test_length_weighting_moves_the_shortest_paths():
    # square a-b-c-d-a; a-b-c is short, a-d-c is long: b carries a-c, d carries nothing
    g = nx.Graph()
    g.add_edge("a", "b", weight=1)
    g.add_edge("b", "c", weight=1)
    g.add_edge("c", "d", weight=10)
    g.add_edge("d", "a", weight=10)
    c = compute_centrality(g)
    assert c.betweenness["b"] > c.betweenness["d"]
    unweighted = compute_centrality(g, weight=None)
    assert abs(unweighted.betweenness["b"] - unweighted.betweenness["d"]) < 1e-9


def test_components_are_computed_separately_and_large_graphs_are_sampled():
    g = nx.union(_path(5), nx.relabel_nodes(_path(3), lambda n: "m" + n))
    c = compute_centrality(g)
    assert abs(c.betweenness["n2"] - 4 / 6) < 1e-9  # unaffected by the other component
    assert c.betweenness["mn1"] == 1.0  # middle of a 3-node path
    big = compute_centrality(_path(50), exact_limit=10, sample_k=20)
    assert big.approximate and big.closeness == {}
    assert big.betweenness["n25"] > big.betweenness["n2"]


def test_top_changes_lists_nodes_that_take_over_paths():
    # ring of 6: removing one node turns the ring into a path, the far side gains
    g = nx.cycle_graph([f"r{i}" for i in range(6)])
    nx.set_edge_attributes(g, 1.0, "weight")
    nx.set_node_attributes(g, "station", "kind")
    before = compute_centrality(g)
    for n in g.nodes:
        g.nodes[n]["bc"] = before.betweenness[n]
    damaged = g.copy()
    damaged.remove_node("r0")
    after = compute_centrality(damaged)
    rows = top_changes(g, after, 3)
    assert rows[0][0] == "r3" and rows[0][2] > rows[0][1]


def test_change_lists_show_stations_only():
    # failure of Dunowo: without the filter the log "Trasy przejmują" showed mostly unnamed
    # junctions J0047, J0050…; they stay in the layer fields, the lists hold stations only
    g = nx.Graph()
    for n, kind, name in [
        ("J0047", "junction", ""),
        ("B0001", "boundary", ""),
        ("OSM0075", "station", "Gościno"),
        ("X0003", "station", ""),  # a station without a name: listed by its id
        ("OSM0012", "station", "Żydowce"),
        ("OSM0001", "station", "Loser"),
    ]:
        g.add_node(n, kind=kind, name=name, bc=0.1, closeness=0.01)
    after = SimpleNamespace(
        betweenness={
            "J0047": 0.9,
            "B0001": 0.8,
            "OSM0075": 0.3,
            "X0003": 0.2,
            "OSM0012": 0.1,  # no gain: not on the list of those who take over routes
            "OSM0001": 0.05,
        },
        closeness={"J0047": 0.0, "B0001": 0.0, "OSM0075": 0.001, "X0003": 0.002},
    )
    assert [r[0] for r in top_changes(g, after, 10)] == ["OSM0075", "X0003"]
    assert [r[0] for r in top_closeness_drops(g, after, 10)] == ["OSM0075", "X0003"]
    # the chart uses the same list (checked on the real Dunowo failure in test_qgis_dock.py)


def test_after_failure_values_use_the_intact_pair_count():
    # path of 7; remove the middle: each half is a 3-node path. Normalised inside the half the
    # middle of a half would get 1.0; against the intact 7-node network it is 1 / 15.
    g = _path(7)
    size = {n: 7 for n in g.nodes}
    g.remove_node("n3")
    local = compute_centrality(g)
    fair = compute_centrality(g, norm_size=size)
    assert local.betweenness["n1"] == 1.0
    assert abs(fair.betweenness["n1"] - 1 / 15) < 1e-9


def test_closeness_is_low_in_a_small_cut_off_fragment():
    # 7-node path, unit lengths; cut the middle: the end of a 3-node half reaches 2 of 6 nodes
    g = _path(7, length=1000.0)  # 1 km per edge: closeness in 1/km
    before = compute_centrality(g)
    assert before.closeness["n3"] == max(before.closeness.values())
    g.remove_node("n3")
    after = compute_centrality(g, reference_size=7)
    plain = compute_centrality(g)  # referenced to the 6 surviving nodes only
    assert after.closeness["n1"] < before.closeness["n1"]
    # n1 reaches n0 and n2 at distance 1: (2/2) * (2/6)
    assert abs(after.closeness["n1"] - 1 / 3) < 1e-9
    assert plain.closeness["n1"] > after.closeness["n1"]


def test_ties_in_the_largest_change_lists_go_alphabetically_by_station_name():
    # two stations with the same change (Dunowo case: "Koszalin Strefa" 0,0072 → 0,0012 and
    # "Koszalin Południe" 0,0071 → 0,0011): the order no longer depends on the order of computation
    g = nx.Graph()
    names = {"A": "Koszalin Strefa", "B": "Koszalin Południe", "C": "Łobez", "D": "Lubin"}
    for n, name in names.items():
        g.add_node(n, kind="station", name=name, bc=0.1, closeness=0.0072)
    g.nodes["B"]["closeness"] = 0.0071
    for order in (["A", "B", "C", "D"], ["D", "C", "B", "A"]):
        after = SimpleNamespace(
            betweenness={n: {"A": 0.2, "B": 0.2, "C": 0.15, "D": 0.15}[n] for n in order},
            closeness={n: {"A": 0.0012, "B": 0.0011, "C": 0.0072, "D": 0.0072}[n] for n in order},
        )
        assert [r[0] for r in top_changes(g, after, 4)] == ["B", "A", "D", "C"]
        assert [r[0] for r in top_closeness_drops(g, after, 2)] == ["B", "A"]
    # Polish alphabet: Ł after L, Ś after S, case does not matter
    assert sorted(["Łobez", "Lubin", "Świnoujście", "szczecin"], key=polish_key) == [
        "Lubin",
        "Łobez",
        "szczecin",
        "Świnoujście",
    ]
