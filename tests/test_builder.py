"""Network builder (``core/builder.py``) on hand-made geometries.

Each test draws a few lines in metres and checks one step of the builder:

* ``test_snapping_gaps_and_junction_contraction`` – ends snapped to stations, a digitising
  gap patched, degree-2 pylons contracted away;
* ``test_boundary_nodes_can_be_sources_and_failure_cuts_stations`` – dead ends in the margin
  strip become boundary nodes (sources when the option is on) and a failure cuts stations;
* ``test_interior_dead_end_is_an_unnamed_station_not_a_source``;
* ``test_parallel_lines_and_self_loops`` – parallel lines → one connection, loops dropped;
* ``test_free_end_on_the_middle_of_another_line_becomes_a_junction`` – un-noded T;
* ``test_gap_patching_does_not_glue_real_junctions_together`` – regression
  (Radom lost in the road network);
* ``test_station_goes_to_the_nearest_node_not_to_a_t_join_met_first``: a node made
  by a T-join inside the tolerance does not take the station from the node on its point;
* ``test_skipped_parts_of_multipart_lines_are_reported``: parts not used are counted;
* ``test_junction_merge_makes_rondo_daszynskiego_one_node`` – on a fragment of the road
  data (``tests/data/rondo_daszynskiego.json``): the 4 nodes of the roundabout ring become one;
* ``test_junction_merge_never_links_nodes_that_were_not_connected``: two roads
  crossing without a junction (bridge) stay apart, whatever the tolerance.
* ``test_area_distance_and_contains`` – the area polygon (``core/area.py``);
* ``test_boundary_from_area_polygon_not_from_the_rectangle``: with the polygon a dead
  end on its border is a boundary node, a dead end inside the 4 % strip is not;
* ``test_boundary_from_area_polygon_keeps_cut_ends_in_place``: steps 1-3 do not move
  a cut point (W1008219649 in the raw data);
* ``test_components_without_stations_are_dropped`` – step 9;
* ``test_boundary_tolerance_keeps_every_cut_point_of_the_raw_data_on_the_region`` – criterion of
  ``BOUNDARY_TOLERANCE_M`` on the raw data (29 cut points, largest distance 0.028 m).
* ``test_one_line_into_three_parallel_lines_and_back_is_one_connection`` – step 7c:
  1 line → 3 parallel lines → 1 line between two stations is one connection, no junction with
  two neighbours is left (the Bieszczady case of the test of the whole of Poland);
* ``test_chain_whose_ends_are_already_connected_joins_that_connection`` – step 7c: the chain is
  joined to the existing connection by the rule of step 7, no multi-edge;
* ``test_chain_contraction_repeats_until_nothing_changes`` – step 7c: a join makes new
  junctions with two neighbours, which are contracted too.

Run: ``uv run pytest`` (no QGIS needed; also in CI, job "lint + core tests").
"""

import json
import math
from pathlib import Path

import networkx as nx
import pytest
from netcascade.core.area import Area
from netcascade.core.builder import (
    BOUNDARY_TOLERANCE_M,
    BuildParams,
    LineInput,
    StationInput,
    build_network,
)
from netcascade.core.cascade import Scenario, node_state_code, run_cascade

ROOT = Path(__file__).resolve().parents[1]


def _stations():
    # A(0,0)  B(1000,0)  C(2000,0) on a row; P = plant at (0,-1000); l5 runs far north
    # so the row is not inside the 4 % boundary margin of the extent
    return [
        StationInput("A", 0, 0, "A"),
        StationInput("B", 1000, 0, "B"),
        StationInput("C", 2000, 0, "C"),
        StationInput("P", 0, -1000, "Elektrownia", is_source=True),
    ]


def test_snapping_gaps_and_junction_contraction():
    lines = [
        LineInput("l1", [(3, 2), (500, 0), (998, 1)]),  # A-B with ends a few metres off
        LineInput("l2", [(1000, 0), (1500, 0)]),  # B -> pylon (technical node)
        LineInput("l3", [(1500.3, 0.2), (2000, 0)]),  # pylon -> C with a 0.36 m gap
        LineInput("l4", [(0, 0), (0, -1000)]),  # A - plant
        LineInput("l5", [(2000, 0), (2000, 9000)]),  # C -> far away: dead end = boundary
    ]
    g, rep = build_network(
        lines,
        _stations(),
        BuildParams(snap_tolerance_m=5, gap_tolerance_m=0.5, boundary_as_source=False),
    )
    assert rep.n_lines_used == 5 and rep.n_stations_matched == 4
    assert rep.n_line_ends_snapped == 2 and rep.n_gaps_patched >= 1
    assert rep.n_junctions_contracted == 1 and rep.n_junction_nodes == 0
    assert rep.n_boundary_nodes == 1 and rep.n_edges == 4
    assert g.has_edge("B", "C") and sorted(g.edges["B", "C"]["line_ids"]) == ["l2", "l3"]
    assert g.edges["B", "C"]["length_m"] > 999
    assert nx.is_connected(g)
    assert g.nodes["P"]["role"] == "source" and g.nodes["A"]["role"] == "transit"


def test_boundary_nodes_can_be_sources_and_failure_cuts_stations():
    lines = [
        LineInput("l1", [(0, 0), (1000, 0)]),
        LineInput("l2", [(1000, 0), (2000, 0)]),
        LineInput("l4", [(0, 0), (0, -1000)]),
        LineInput("l5", [(2000, 0), (2000, 9000)]),
    ]
    g, rep = build_network(
        lines, _stations(), BuildParams(snap_tolerance_m=5, boundary_as_source=True)
    )
    assert rep.n_sources == 2  # plant + boundary
    # switch off B: C still supplied via the boundary node, A via the plant
    r = run_cascade(g, Scenario("topological", ["B"], compute_efficiency=False))
    codes = {n: node_state_code(r.node_state[n]) for n in g}
    assert codes["B"] == "initial" and codes["A"] == "ok" and codes["C"] == "ok"
    # without boundary sources C is cut off when B fails
    g2, _ = build_network(
        lines, _stations(), BuildParams(snap_tolerance_m=5, boundary_as_source=False)
    )
    r2 = run_cascade(g2, Scenario("topological", ["B"], compute_efficiency=False))
    assert node_state_code(r2.node_state["C"]) == "cut"


def test_interior_dead_end_is_an_unnamed_station_not_a_source():
    lines = [
        LineInput("l1", [(0, 0), (1000, 0)]),
        LineInput("l2", [(1000, 0), (2000, 0)]),
        LineInput("l4", [(0, 0), (0, -1000)]),
        LineInput("l5", [(2000, 0), (2000, 9000)]),  # leaves the area: boundary
        LineInput("l6", [(1000, 0), (1000, 300)]),  # stops in the middle of nowhere
    ]
    g, rep = build_network(lines, _stations(), BuildParams(snap_tolerance_m=5))
    assert rep.n_boundary_nodes == 1 and rep.n_unnamed_stations == 1
    unnamed = next(n for n, d in g.nodes(data=True) if d.get("origin") == "line_end")
    assert g.nodes[unnamed]["kind"] == "station" and g.nodes[unnamed]["role"] == "transit"
    assert unnamed.startswith("X") and rep.n_station_nodes == 5  # 4 named + 1 unnamed
    assert rep.n_sources == 2  # plant + boundary only


def test_parallel_lines_and_self_loops():
    lines = [
        LineInput("l1", [(0, 0), (500, 100), (1000, 0)]),
        LineInput("l2", [(0, 0), (500, -100), (1000, 0)]),
        LineInput("loop", [(0, 0), (2, 0)]),  # both ends snap to A -> skipped
    ]
    g, rep = build_network(lines, _stations()[:2], BuildParams(snap_tolerance_m=5))
    assert rep.n_lines_used == 2 and g.number_of_edges() == 1
    assert (
        g.edges["A", "B"]["n_edges"] == 2
        and g.edges["A", "B"]["length_m"] < g.edges["A", "B"]["length_m_sum"]
    )


def test_free_end_on_the_middle_of_another_line_becomes_a_junction():
    # A - C straight through (1000, 0) with no vertex there; a branch from P ends 3 m off the line
    lines = [
        LineInput("l1", [(0, 0), (700, 0), (1300, 0), (2000, 0)]),
        LineInput("l2", [(0, -1000), (1000, -3)]),  # ends 3 m south of l1's middle
        LineInput("l3", [(0, 0), (-9000, 0)]),  # leaves the area: boundary
        LineInput("l4", [(2000, 0), (2000, 6000)]),  # leaves the area: boundary
    ]
    stations = [
        StationInput("A", 0, 0, "A"),
        StationInput("C", 2000, 0, "C"),
        StationInput("P", 0, -1000, "Elektrownia", is_source=True),
    ]
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=5, gap_tolerance_m=30))
    assert rep.n_t_joins == 1 and rep.n_unnamed_stations == 0 and rep.n_boundary_nodes == 2
    assert rep.n_junction_nodes == 1 and rep.n_components == 1
    j = next(n for n, d in g.nodes(data=True) if d["kind"] == "junction")
    assert g.degree(j) == 3 and round(g.nodes[j]["y"]) == 0 and round(g.nodes[j]["x"]) == 1000
    # with a tolerance smaller than the gap (0.5 m) the branch stays a dead end
    _, rep2 = build_network(lines, stations, BuildParams(snap_tolerance_m=5, gap_tolerance_m=0.5))
    assert rep2.n_t_joins == 0 and rep2.n_unnamed_stations == 1


def test_gap_patching_does_not_glue_real_junctions_together():
    # two road junctions 22 m apart, each a real node where lines meet: they must stay apart
    stations = [
        StationInput("R", 0, 0, "Radom", is_source=True),
        StationInput("N", 22, 0, "N"),
        StationInput("A", -1000, 0, "A"),
        StationInput("B", 1000, 0, "B"),
        StationInput("C", 0, 1000, "C"),
    ]
    lines = [
        LineInput("l1", [(-1000, 0), (0, 0)]),
        LineInput("l2", [(0, 0), (22, 0)]),
        LineInput("l3", [(22, 0), (1000, 0)]),
        LineInput("l4", [(0, 0), (0, 1000)]),
    ]
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=50, gap_tolerance_m=30))
    assert "R" in g and "N" in g and g.nodes["R"]["role"] == "source"
    assert rep.n_gaps_patched == 0 and rep.n_stations_matched == 5


def _plant_site():
    # plant P: 400 x 400 m area around (0, -1000), point at its centroid; inside it a substation
    # S of the plant (its lines end there); W = a grid station 120 m outside the area
    square = [[(-200, -1200), (200, -1200), (200, -800), (-200, -800)]]
    stations = [
        StationInput("A", 0, 2000, "A"),
        StationInput("P", 0, -1000, "Elektrownia", is_source=True, outline=square),
        StationInput("S", 150, -850, "Stacja elektrowni", attrs={"power": "substation"}),
        StationInput("W", 0, -680, "GPZ", attrs={"power": "substation"}),
    ]
    lines = [
        LineInput("l1", [(0, 2000), (150, -850)]),  # A -> the plant's substation S
        LineInput("l2", [(0, 2000), (-180, -1190)]),  # A -> a gate inside the plant area
        LineInput("l3", [(0, -680), (0, 2000)]),  # GPZ W -> A
    ]
    return lines, stations


def test_source_buffer_aggregates_objects_and_line_ends_into_the_plant():
    lines, stations = _plant_site()
    # step 0 off: the plant point is 212 m from its gate and 212 m from S, so with a 150 m
    # snapping tolerance it gets no line at all; S and W are stations of their own
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=150))
    assert "P" not in g and {"S", "W"} <= set(g) and rep.absorbed == []
    # buffer 0 m: S (inside the area) is absorbed, W (outside) is not; both lines into the
    # plant end in its node, which keeps its own id, name and role
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=150, source_buffer_m=0))
    assert [a["station_id"] for a in rep.absorbed] == ["S"] and rep.absorbed[0]["in_outline"]
    assert "S" not in g and "W" in g and g.nodes["P"]["role"] == "source"
    assert g.nodes["P"]["absorbed"] == "S Stacja elektrowni" and g.degree("P") == 1
    assert sorted(g.edges["A", "P"]["line_ids"]) == ["l1", "l2"]
    assert rep.n_ends_in_source_area == 2 and rep.sources_without_outline == []
    assert "S" not in rep.unmatched_station_ids
    # buffer 150 m: the grid station W (120 m from the area) is absorbed too, outside the outline
    _, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=150, source_buffer_m=150))
    w = next(a for a in rep.absorbed if a["station_id"] == "W")
    assert w["dist_m"] == 120.0 and not w["in_outline"] and w["power"] == "substation"


def test_source_buffer_from_the_point_when_the_plant_has_no_outline():
    lines, stations = _plant_site()
    stations[1].outline = None
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=150, source_buffer_m=250))
    assert rep.sources_without_outline == ["P"]
    assert {a["station_id"] for a in rep.absorbed} == {"S"}  # S 212 m, W 320 m from the point
    assert g.nodes["P"]["role"] == "source" and "A" in set(g.neighbors("P"))


def test_source_buffer_does_not_copy_roles_and_never_absorbs_a_source():
    lines, stations = _plant_site()
    stations[2].is_source = True  # a second source inside the plant area stays a node of its own
    stations[3].attrs["role"] = "source"  # a role field value alone does not make W a source
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=150, source_buffer_m=0))
    assert rep.absorbed == [] and g.nodes["S"]["role"] == "source"
    assert g.nodes["W"]["role"] == "transit"


def test_station_goes_to_the_nearest_node_not_to_a_t_join_met_first():
    # l0 passes 20 m north of S; the free end of l1 (60 m from S, so not snapped) lands on the
    # middle of l0 (T-join at (40, 20), 44.7 m from S) – that node is created before the node
    # of l2, which ends on S itself. The station must go to the node on its point.
    lines = [
        LineInput("l0", [(-500, 20), (500, 20)]),
        LineInput("l1", [(40, 45), (40, 3000)]),
        LineInput("l2", [(0, -3), (0, -2000)]),
    ]
    # station E at the east end of l0 keeps that component in the graph (step 9 drops
    # components without any station)
    stations = [StationInput("S", 0, 0, "S"), StationInput("E", 500, 20, "E")]
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=50, gap_tolerance_m=30))
    assert rep.n_t_joins == 1 and rep.n_stations_matched == 2
    assert (g.nodes["S"]["x"], g.nodes["S"]["y"]) == (0, 0) and g.nodes["S"]["snap_dist_m"] == 0
    assert rep.n_unnamed_stations == 0  # with "first met" the node on S was an unnamed station
    t_join = next(n for n, d in g.nodes(data=True) if (round(d["x"]), round(d["y"])) == (40, 20))
    assert g.nodes[t_join]["kind"] == "junction" and g.degree(t_join) == 3


def test_skipped_parts_of_multipart_lines_are_reported():
    lines = [
        LineInput("l1", [(0, 0), (1000, 0)], n_skipped_parts=2, skipped_length_m=1500.0),
        LineInput("l2", [(1000, 0), (2000, 0)]),
    ]
    _, rep = build_network(lines, _stations(), BuildParams(snap_tolerance_m=5))
    assert rep.n_multipart_lines == 1 and rep.n_parts_skipped == 2
    assert rep.skipped_parts_length_km == 1.5


RONDO = ["N002082", "N002083", "N012325", "N012326"]  # nodes of the ring (55-59 m apart)


def _rondo(merge):
    """Build the road fragment around Rondo Daszyńskiego with the "drogi" defaults (snap 200 m)."""
    data = json.loads(
        (Path(__file__).parent / "data" / "rondo_daszynskiego.json").read_text("utf-8")
    )
    stations = [StationInput(i, x, y, i, role == "source") for i, x, y, role in data["nodes"]]
    lines = [LineInput(i, [tuple(c) for c in coords]) for i, _, _, coords in data["edges"]]
    return build_network(lines, stations, BuildParams(snap_tolerance_m=200, junction_merge_m=merge))


def test_junction_merge_makes_rondo_daszynskiego_one_node():
    g0, r0 = _rondo(None)  # before: every crossing of the ring is a node
    assert set(RONDO) <= set(g0.nodes) and r0.n_merge_groups == 0
    assert sum(1 for u, v in g0.edges if u in RONDO and v in RONDO) == 4
    g1, r1 = _rondo(60.0)  # after: one node for the roundabout
    left = [n for n in RONDO if n in g1]
    assert len(left) == 1 and r1.n_merge_groups == 1 and r1.n_nodes_merged == 3
    node = left[0]
    assert sorted(g1.nodes[node]["merged"].split("; ") + [node]) == RONDO
    assert r1.n_connections_inside_merged == 4 and round(r1.merged_length_km, 3) == 0.230
    assert g1.degree(node) == 8  # Prosta, Towarowa, Kasprzaka… all reach the one node
    assert g1.number_of_nodes() == g0.number_of_nodes() - 3
    assert nx.number_connected_components(g1) == nx.number_connected_components(g0)
    # the merged node lies at the centroid of the ring
    assert abs(g1.nodes[node]["x"] - sum(g0.nodes[n]["x"] for n in RONDO) / 4) < 1e-6
    g2, r2 = _rondo(50.0)  # below the shortest ring segment (55.6 m): nothing merged
    assert set(RONDO) <= set(g2.nodes) and r2.n_merge_groups == 0


def test_junction_merge_never_links_nodes_that_were_not_connected():
    # two roads crossing on a bridge: A (west-east road) and B (north-south road) are 10 m apart
    # but not connected. With a tolerance longer than every segment each road collapses into
    # one node, and the two roads still do not meet.
    stations = [StationInput("W", -300, 0), StationInput("E", 300, 5), StationInput("A", 0, 0)]
    stations += [StationInput("N", 0, 300), StationInput("S", 10, -300), StationInput("B", 10, 0)]
    lines = [
        LineInput("we1", [(-300, 0), (0, 0)]),
        LineInput("we2", [(0, 0), (300, 5)]),
        LineInput("ns1", [(0, 300), (10, 0)]),
        LineInput("ns2", [(10, 0), (10, -300)]),
    ]
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=5, junction_merge_m=500))
    assert rep.n_merge_groups == 2 and rep.n_nodes_merged == 4
    assert g.number_of_nodes() == 2 and g.number_of_edges() == 0
    assert nx.number_connected_components(g) == 2


# ------------------------------------------------------------- area polygon

# a study area with a slanting east border: x from 0 to 10 km, the east edge runs from
# (10 000, 0) to (6 000, 10 000); the rectangle of the data is 0..10 000 × 0..10 000
AREA = [[(0, 0), (10_000, 0), (6_000, 10_000), (0, 10_000)]]


def test_area_distance_and_contains():
    a = Area(AREA)
    assert a.contains(5_000, 5_000) and not a.contains(9_000, 9_000)
    assert a.distance(0, 5_000) == 0 and abs(a.distance(-30, 5_000) - 30) < 1e-9
    # the slanting edge: (8 000, 5 000) lies on it
    assert a.distance(8_000, 5_000) < 1e-9 and a.distance(5_000, 5_000) > 2_000


def _area_network():
    # station S in the middle feeds: l1 to the slanting border (cut point (8 000, 5 000), far from
    # the 4 % strip of the rectangle), l2 to a dead end 300 m from the west edge (inside the
    # strip, 300 m inside the polygon), l3 to the south border (0 on the polygon)
    lines = [
        LineInput("l1", [(5_000, 5_000), (8_000, 5_000)]),
        LineInput("l2", [(5_000, 5_000), (300, 5_000)]),
        LineInput("l3", [(5_000, 5_000), (5_000, 0)]),
        LineInput("l4", [(0, 10_000), (0, 9_000)]),  # makes the rectangle 0..10 000
        LineInput("l5", [(10_000, 0), (9_500, 0)]),
    ]
    return lines, [StationInput("S", 5_000, 5_000, "S")]


def test_boundary_from_area_polygon_not_from_the_rectangle():
    lines, stations = _area_network()
    g_rect, rep_rect = build_network(lines, stations, BuildParams(snap_tolerance_m=5))
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=5, boundary=AREA))
    kind = {(round(d["x"]), round(d["y"])): d["kind"] for _, d in g.nodes(data=True)}
    kind_rect = {(round(d["x"]), round(d["y"])): d["kind"] for _, d in g_rect.nodes(data=True)}
    assert rep_rect.boundary_rule == "margin" and rep.boundary_rule == "area"
    assert rep.boundary_tolerance_m == BOUNDARY_TOLERANCE_M == 0.1
    # rectangle: the cut on the slanting border is an unnamed station, the end 300 m inside
    # the area is taken for a boundary node; polygon: the other way round
    assert kind_rect[(8_000, 5_000)] == "station" and kind_rect[(300, 5_000)] == "boundary"
    assert kind[(8_000, 5_000)] == "boundary" and kind[(300, 5_000)] == "station"
    assert kind[(5_000, 0)] == "boundary"
    assert g.graph["boundary_rule"] == "area"


def test_boundary_from_area_polygon_keeps_cut_ends_in_place():
    # W1008219649 in the raw data: a 19.5 m piece from a branch point to the border. With the
    # polygon its cut end stays on the border; without it, step 2 (30 m) glues it onto the
    # branch point and the line leaving the area vanishes.
    lines = [
        LineInput("a", [(5_000, 5_000), (5_000, 19.5)]),
        LineInput("b", [(5_000, 19.5), (9_000, 19.5)]),
        LineInput("cut", [(5_000, 19.5), (5_000, 0)]),
        LineInput("n", [(0, 10_000), (0, 9_000)]),
    ]
    stations = [StationInput("S", 5_000, 5_000, "S"), StationInput("E", 9_000, 19.5, "E")]
    p = {"snap_tolerance_m": 5, "gap_tolerance_m": 30}
    g_rect, rep_rect = build_network(lines, stations, BuildParams(**p))
    g, rep = build_network(lines, stations, BuildParams(**p, boundary=AREA))
    assert rep_rect.n_gaps_patched == 1 and rep_rect.n_lines_same_node == 1
    assert not any(round(d["y"]) == 0 for _, d in g_rect.nodes(data=True))
    # the cut end and both ends of "n" (it runs on the west border)
    assert rep.n_ends_on_boundary == 3 and rep.n_gaps_patched == 0
    cut = next(n for n, d in g.nodes(data=True) if (round(d["x"]), round(d["y"])) == (5_000, 0))
    assert g.nodes[cut]["kind"] == "boundary" and g.nodes[cut]["role"] == "source"


def test_components_without_stations_are_dropped():
    # a line along the border enters the area for 200 m: two cut points, no station in between
    lines = [
        LineInput("main", [(5_000, 5_000), (5_000, 0)]),
        LineInput("piece", [(2_000, 0), (2_000, 100), (2_200, 100), (2_200, 0)]),
        LineInput("n", [(0, 10_000), (0, 9_000)]),
    ]
    g, rep = build_network(
        lines,
        [StationInput("S", 5_000, 5_000, "S")],
        BuildParams(snap_tolerance_m=5, boundary=AREA),
    )
    # "piece" (2 boundary nodes) and "n" (a line on the west border: 2 boundary nodes) go
    assert rep.n_stationless_components == 2 and rep.n_stationless_nodes == 4
    assert abs(rep.stationless_length_km - 1.4) < 1e-9
    assert set(g.nodes) == {"S", "B0001"} and rep.n_boundary_nodes == 1
    assert nx.number_connected_components(g) == 1


def test_boundary_tolerance_keeps_every_cut_point_of_the_raw_data_on_the_region():
    """Criterion of ``BOUNDARY_TOLERANCE_M``: the smallest value at
    which every point where ``fetch_osm_power.py`` cut a line lies on the layer ``region``,
    rounded up to 0.1 m (precision of the node coordinates); no other line end is that close."""
    pyogrio = pytest.importorskip("pyogrio")
    pytest.importorskip("pyproj")
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    from fetch_osm_power import cut_points

    gpkg = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw.gpkg"
    edges = pyogrio.read_dataframe(gpkg, layer="edges")
    region = pyogrio.read_dataframe(gpkg, layer="region").geometry.iloc[0]
    area = Area([[c[:2] for c in list(region.exterior.coords)[:-1]]])
    cuts = cut_points(edges)
    worst = max(area.distance(*c) for _, c in cuts)
    assert len(cuts) == 29 and 0.02 < worst < 0.03  # 0.028 m
    assert BOUNDARY_TOLERANCE_M == math.ceil(worst * 10) / 10 == 0.1
    cut_set = {c for _, c in cuts}
    others = [
        area.distance(*c[:2])
        for g in edges.geometry
        for c in (g.coords[0], g.coords[-1])
        if c[:2] not in cut_set
    ]
    assert min(others) > 18  # 18.7 m: the branch point at the end of W1008219649


# ------------------------------------------------------------- step 7c


def _two_stations():
    return [StationInput("S1", 0, 0, "S1"), StationInput("S2", 4000, 0, "S2")]


def _three_parallel(a, b, tag):
    """Three parallel lines from ``a`` to ``b``: straight and two bowed 50 m to each side."""
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    return [
        LineInput(f"{tag}1", [a, b]),
        LineInput(f"{tag}2", [a, (mid[0], mid[1] + 50), b]),
        LineInput(f"{tag}3", [a, (mid[0], mid[1] - 50), b]),
    ]


def _no_junction_with_two_neighbours(g):
    return not any(d["kind"] == "junction" and g.degree(n) == 2 for n, d in g.nodes(data=True))


def test_one_line_into_three_parallel_lines_and_back_is_one_connection():
    # S1 -- 1 line -- J1 == 3 parallel lines == J2 -- 1 line -- S2. In the multigraph J1 and J2
    # have degree 4, so step 6 keeps them; after step 7 each has two neighbours (step 7c)
    lines = [
        LineInput("in", [(0, 0), (1000, 0)]),
        *_three_parallel((1000, 0), (3000, 0), "par"),
        LineInput("out", [(3000, 0), (4000, 0)]),
    ]
    g, rep = build_network(lines, _two_stations(), BuildParams(snap_tolerance_m=5))
    assert rep.n_junctions_contracted == 0 and rep.n_junctions_contracted_simple == 2
    assert sorted(g.nodes) == ["S1", "S2"] and g.number_of_edges() == 1
    assert rep.n_junction_nodes == 0 and _no_junction_with_two_neighbours(g)
    e = g.edges["S1", "S2"]
    bowed = 2 * math.hypot(1000, 50)
    assert sorted(e["line_ids"]) == ["in", "out", "par1", "par2", "par3"]
    assert len(e["parts"]) == 5 and e["n_edges"] == 1  # one route along the whole chain
    assert e["length_m"] == pytest.approx(4000)  # sum of the shortest parallel lines
    assert e["weight"] == pytest.approx(4000)
    assert e["length_m_sum"] == pytest.approx(4000 + 2 * bowed)  # every line, total km kept
    assert rep.total_length_km == pytest.approx((4000 + 2 * bowed) / 1000)


def test_chain_whose_ends_are_already_connected_joins_that_connection():
    # as above, plus a direct line S1 - S2 on a detour: the chain S1 - S2 is joined to it
    detour = [(0, 0), (2000, 3000), (4000, 0)]
    lines = [
        LineInput("in", [(0, 0), (1000, 0)]),
        *_three_parallel((1000, 0), (3000, 0), "par"),
        LineInput("out", [(3000, 0), (4000, 0)]),
        LineInput("direct", detour),
    ]
    g, rep = build_network(lines, _two_stations(), BuildParams(snap_tolerance_m=5))
    assert rep.n_junctions_contracted_simple == 2 and g.number_of_edges() == 1
    e = g.edges["S1", "S2"]
    assert e["n_edges"] == 2  # the chain (one route) + the direct line, as in step 7
    assert e["length_m"] == pytest.approx(4000)  # the shorter of the two
    assert e["length_m_sum"] == pytest.approx(
        4000 + 4 * math.hypot(1000, 50) + 2 * math.hypot(2000, 3000)
    )
    assert "direct" in e["line_ids"] and len(e["parts"]) == 6


def test_chain_contraction_repeats_until_nothing_changes():
    # S1 - Ja; Ja - Jb straight; Ja - Jx - Jb with three parallel lines Jx - Jb; Jb - S2.
    # Jx (degree 4 in the multigraph) goes first, its chain is joined to Ja - Jb, and then Ja
    # and Jb are left with two neighbours each: everything ends as one connection S1 - S2
    lines = [
        LineInput("in", [(0, 0), (1000, 0)]),
        LineInput("straight", [(1000, 0), (3000, 0)]),
        LineInput("up", [(1000, 0), (2000, 1000)]),
        *_three_parallel((2000, 1000), (3000, 0), "par"),
        LineInput("out", [(3000, 0), (4000, 0)]),
    ]
    g, rep = build_network(lines, _two_stations(), BuildParams(snap_tolerance_m=5))
    assert rep.n_junctions_contracted == 0 and rep.n_junctions_contracted_simple == 3
    assert sorted(g.nodes) == ["S1", "S2"] and _no_junction_with_two_neighbours(g)
    e = g.edges["S1", "S2"]
    assert e["n_edges"] == 1 and e["length_m"] == pytest.approx(4000)
    assert len(e["line_ids"]) == 7
