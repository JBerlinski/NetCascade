"""OSM dead-end check (``core/osm_check.py``) with a fake Overpass response (offline).

The fake ``fetch`` returns hand-written Overpass elements, so every verdict can be produced
without internet: graph station nearby, OSM station, boundary, gap (line continues), end;
a failing fetch is reported, not raised; the ``other`` profile skips OSM; the query has one
block per point; a boundary candidate stays a boundary; a line running through the
point is a continuation but a parallel line 100 m away is not; substations mapped as
relations are recognised; a plant is a source only from 10 MW and a plant without the output
tag is not; a ``minor_line`` way is not a continuation of a high-voltage line and the
road profile asks only for the classes of ``fetch_osm_roads.py``. With the area
polygon: a boundary node on the border stays a boundary node even with a station 200 m
away, "the line leaves the area" is measured against the polygon, not the rectangle, and
components left without any station after the verdicts are dropped. Step 7c after the
verdicts: a junction left with two neighbours by ``near_station`` is contracted, and the
connection of a dead end to the station it is joined to is dropped as a loop and counted. "Przerwij": an
answer that comes after the cancel is dropped, a closed cache writes nothing, ``overpass_fetch``
tries no further mirror and logs nothing once cancelled.

Run: ``uv run pytest`` (no QGIS needed; also in CI, job "lint + core tests").
"""

import math

import pytest
from netcascade.core.builder import BuildParams, LineInput, StationInput, build_network
from netcascade.core.osm_check import (
    VERDICT_BOUNDARY,
    VERDICT_END,
    VERDICT_GAP,
    VERDICT_NEAR_STATION,
    VERDICT_STATION,
    VERDICT_UNKNOWN,
    apply_checks,
    build_query,
    check_dead_ends,
    dead_ends,
)
from netcascade.core.profiles import MIN_SOURCE_PLANT_MW, PROFILES, plant_output_mw

# metric "CRS": 1 unit = 1 m, origin at lat 53, lon 15; to_latlon is a plain scaling
LAT0, LON0 = 53.0, 15.0
M_PER_DEG_LAT, M_PER_DEG_LON = 110_574.0, 111_320.0 * 0.6018


def to_latlon(x, y):
    return LAT0 + y / M_PER_DEG_LAT, LON0 + x / M_PER_DEG_LON


def _network():
    stations = [
        StationInput("A", 0, 0, "A"),
        StationInput("B", 1000, 0, "B"),
        StationInput("P", 0, -1000, "Elektrownia", is_source=True),
    ]
    lines = [
        LineInput("l1", [(0, 0), (1000, 0)]),
        LineInput("l2", [(0, 0), (0, -1000)]),
        LineInput("l3", [(1000, 0), (1000, 9000)]),  # north: inside the margin -> boundary
        LineInput("l4", [(1000, 0), (3000, 0)]),  # ends 2 km east with no station -> unnamed
        LineInput("l5", [(0, 0), (0, 2000)]),  # ends 2 km north, no station
        LineInput("l6", [(1000, 0), (1000, -150)]),  # ends 150 m from station B
        LineInput("l7", [(0, 0), (-2000, 0)]),  # ends 2 km west, no station
        # a wide detour A -> B so that the dead ends above are not inside the extent margin
        LineInput("l8", [(0, 0), (-3000, 4000)]),
        LineInput("l9", [(-3000, 4000), (4000, 4000)]),
        LineInput("l10", [(4000, 4000), (1000, 0)]),
    ]
    return build_network(lines, stations, BuildParams(snap_tolerance_m=5))


def _osm_elements(graph):
    """Fake OSM: a substation at l4's end, another line continuing at l5's end,
    a line leaving the extent at the boundary node, nothing at l7's end."""
    ends = {}
    for n, d in graph.nodes(data=True):
        ends[(round(d["x"]), round(d["y"]))] = n
    lat_e, lon_e = to_latlon(3000, 20)
    lat_n, lon_n = to_latlon(0, 2000)
    lat_b, lon_b = to_latlon(1000, 9000)
    return [
        {
            "type": "node",
            "id": 1,
            "lat": lat_e,
            "lon": lon_e,
            "tags": {"power": "substation", "name": "GPZ Wschód"},
        },
        {
            "type": "way",
            "id": 2,
            "tags": {"power": "line"},
            "geometry": [
                {"lat": lat_n, "lon": lon_n},
                {"lat": lat_n + 0.02, "lon": lon_n},
            ],
        },
        {
            "type": "way",
            "id": 3,
            "tags": {"power": "line"},
            "geometry": [{"lat": to_latlon(0, 0)[0], "lon": lon_n}, {"lat": lat_n, "lon": lon_n}],
        },
        {
            "type": "way",
            "id": 4,
            "tags": {"power": "line"},
            "geometry": [{"lat": lat_b, "lon": lon_b}, {"lat": lat_b + 0.1, "lon": lon_b}],
        },
    ]


def test_dead_end_verdicts_and_reclassification():
    g, rep = _network()
    assert rep.n_boundary_nodes == 1 and rep.n_unnamed_stations == 4
    ids = dead_ends(g)
    assert len(ids) == 5
    elements = _osm_elements(g)
    queries = []

    def fetch(q):
        queries.append(q)
        return elements

    extent = (*to_latlon(-3000, -1000), *to_latlon(4000, 9000))
    summary = check_dead_ends(g, to_latlon, extent, PROFILES["power"], 300.0, fetch=fetch)
    assert len(queries) == 1 and '["power"~"^(substation|plant)$"]' in queries[0]
    by = {c.node_id: c for c in summary.checks}
    verdict = {(round(g.nodes[n]["x"]), round(g.nodes[n]["y"])): c.verdict for n, c in by.items()}
    assert verdict[(3000, 0)] == VERDICT_STATION
    assert verdict[(0, 2000)] == VERDICT_GAP
    assert verdict[(1000, 9000)] == VERDICT_BOUNDARY
    assert verdict[(1000, -150)] == VERDICT_NEAR_STATION
    assert verdict[(-2000, 0)] == VERDICT_END
    near = next(c for c in by.values() if c.verdict == VERDICT_NEAR_STATION)
    assert near.near_station_name == "B" and near.near_station_dist_m == 150.0

    n_nodes = g.number_of_nodes()
    changed = apply_checks(g, summary, boundary_as_source=True)
    assert changed == 3  # OSM station named, 150 m dead end merged into B, gap -> junction
    north = next(n for n, d in g.nodes(data=True) if round(d["y"]) == 2000 and round(d["x"]) == 0)
    assert g.nodes[north]["kind"] == "junction" and g.nodes[north]["osm_check"] == VERDICT_GAP
    assert summary.n_merged == 1 and g.number_of_nodes() == n_nodes - 1
    assert near.node_id not in g and g.has_edge("B", "B") is False
    assert g.nodes["B"]["osm_check"] == VERDICT_NEAR_STATION
    east = next(n for n, d in g.nodes(data=True) if round(d["x"]) == 3000)
    assert g.nodes[east]["name"] == "GPZ Wschód" and g.nodes[east]["origin"] == "osm"
    assert g.nodes[east]["role"] == "transit" and g.nodes[east]["osm_ref"] == "node/1"
    assert sum(1 for _, d in g.nodes(data=True) if d["kind"] == "boundary") == 1


def test_fetch_failure_is_reported_not_raised():
    g, _ = _network()

    def fetch(q):
        raise RuntimeError("no internet")

    extent = (52.0, 14.0, 54.0, 16.0)
    summary = check_dead_ends(g, to_latlon, extent, PROFILES["power"], fetch=fetch)
    assert summary.error == "no internet"
    assert {c.verdict for c in summary.checks} == {VERDICT_UNKNOWN, VERDICT_NEAR_STATION}
    assert apply_checks(g, summary, True) == 1  # the near-station merge needs no OSM


def test_other_profile_skips_osm():
    g, _ = _network()
    summary = check_dead_ends(g, to_latlon, (52, 14, 54, 16), PROFILES["other"])
    assert summary.n_queried == 0 and len(summary.checks) == 5


def test_query_has_one_block_per_point():
    q = build_query([(53.0, 15.0), (53.1, 15.1)], PROFILES["road"], 250)
    assert q.count("around:250") == 4 and "highway" in q and "place" in q


def test_boundary_candidate_stays_boundary_even_if_osm_shows_nothing():
    g, _ = _network()
    bnd = next(n for n, d in g.nodes(data=True) if d["kind"] == "boundary")
    summary = check_dead_ends(
        g,
        to_latlon,
        (*to_latlon(-3000, -1000), *to_latlon(4000, 9000)),
        PROFILES["power"],
        300.0,
        fetch=lambda q: [],
    )
    c = next(c for c in summary.checks if c.node_id == bnd)
    assert c.verdict == VERDICT_BOUNDARY
    apply_checks(g, summary, boundary_as_source=True)
    assert g.nodes[bnd]["kind"] == "boundary" and g.nodes[bnd]["role"] == "source"


def test_single_osm_line_running_through_the_point_is_a_continuation():
    # the input line was clipped in the middle of an OSM way: one way passes through
    g, _ = _network()
    west = next(n for n, d in g.nodes(data=True) if round(d["x"]) == -2000)
    lat, lon = to_latlon(-2000, 0)
    through = [
        {
            "type": "way",
            "id": 5,
            "tags": {"power": "line"},
            "geometry": [{"lat": lat, "lon": lon + 0.005}, {"lat": lat, "lon": lon - 0.005}],
        }
    ]
    summary = check_dead_ends(
        g,
        to_latlon,
        (*to_latlon(-3000, -1000), *to_latlon(4000, 9000)),
        PROFILES["power"],
        300.0,
        fetch=lambda q: through,
    )
    c = next(c for c in summary.checks if c.node_id == west)
    assert c.verdict == VERDICT_GAP and c.n_osm_lines == 1


def test_parallel_line_100_m_away_is_not_a_continuation():
    g, _ = _network()
    west = next(n for n, d in g.nodes(data=True) if round(d["x"]) == -2000)
    lat, lon = to_latlon(-2000, 0)
    lat2, _ = to_latlon(-2000, 100)
    parallel = [
        {
            "type": "way",
            "id": 9,
            "tags": {"power": "line"},
            "geometry": [{"lat": lat2, "lon": lon - 0.05}, {"lat": lat2, "lon": lon + 0.05}],
        }
    ]
    summary = check_dead_ends(
        g,
        to_latlon,
        (*to_latlon(-3000, -1000), *to_latlon(4000, 9000)),
        PROFILES["power"],
        300.0,
        fetch=lambda q: parallel,
    )
    c = next(c for c in summary.checks if c.node_id == west)
    assert c.verdict == VERDICT_END and c.n_osm_lines == 0


def test_substation_relation_is_recognised():
    g, _ = _network()
    west = next(n for n, d in g.nodes(data=True) if round(d["x"]) == -2000)
    lat, lon = to_latlon(-2000, 0)
    rel = [
        {
            "type": "relation",
            "id": 77,
            "tags": {"power": "substation"},
            "members": [
                {
                    "type": "way",
                    "ref": 1,
                    "role": "outer",
                    "geometry": [
                        {"lat": lat, "lon": lon + 0.001},
                        {"lat": lat, "lon": lon + 0.002},
                    ],
                }
            ],
        }
    ]
    summary = check_dead_ends(
        g,
        to_latlon,
        (*to_latlon(-3000, -1000), *to_latlon(4000, 9000)),
        PROFILES["power"],
        300.0,
        fetch=lambda q: rel,
    )
    c = next(c for c in summary.checks if c.node_id == west)
    assert c.verdict == VERDICT_STATION and c.osm_name == "" and c.osm_ref == "relation/77"


def _check_one_dead_end(elements):
    """Check only the unnamed station at the east end of l4 (3000, 0) against ``elements``."""
    g, _ = _network()
    extent = (*to_latlon(-3000, -1000), *to_latlon(4000, 9000))
    summary = check_dead_ends(
        g, to_latlon, extent, PROFILES["power"], 300.0, fetch=lambda q: elements
    )
    by_xy = {
        (round(g.nodes[c.node_id]["x"]), round(g.nodes[c.node_id]["y"])): c for c in summary.checks
    }
    return by_xy[(3000, 0)]


def test_plant_is_a_source_only_from_the_threshold_like_in_the_download_script():
    lat, lon = to_latlon(3000, 20)

    def plant(output):
        tags = {"power": "plant", "name": "Farma"}
        if output is not None:
            tags["plant:output:electricity"] = output
        return [{"type": "node", "id": 9, "lat": lat, "lon": lon, "tags": tags}]

    assert MIN_SOURCE_PLANT_MW == 10.0
    big = _check_one_dead_end(plant("908 MW"))
    assert big.verdict == VERDICT_STATION and big.osm_is_source and big.osm_plant_mw == 908.0
    small = _check_one_dead_end(plant("2.5 MW"))
    assert small.verdict == VERDICT_STATION and small.osm_is_plant and not small.osm_is_source
    untagged = _check_one_dead_end(plant(None))
    assert untagged.osm_is_plant and untagged.osm_plant_mw is None and not untagged.osm_is_source
    assert plant_output_mw({"plant:output:electricity": "1,2 GW"}) == 1200.0
    # the threshold comes from the panel field: 2,5 MW counts from a 2 MW threshold on,
    # and the summary keeps the value used
    g, _ = _network()
    extent = (*to_latlon(-3000, -1000), *to_latlon(4000, 9000))
    for mw, expected in ((2.0, True), (10.0, False)):
        summary = check_dead_ends(
            g,
            to_latlon,
            extent,
            PROFILES["power"],
            300.0,
            fetch=lambda q: plant("2.5 MW"),
            min_plant_mw=mw,
        )
        c = next(c for c in summary.checks if c.osm_is_plant)
        assert c.osm_is_source is expected and summary.min_plant_mw == mw
    assert plant_output_mw({"plant:output:electricity": "yes"}) is None


def test_minor_line_is_the_end_of_the_network_not_a_gap():
    lat, lon = to_latlon(3000, 0)

    def way(power):  # an OSM line running on through the dead end at (3000, 0)
        return [
            {
                "type": "way",
                "id": 7,
                "tags": {"power": power},
                "geometry": [{"lat": lat, "lon": lon - 0.01}, {"lat": lat, "lon": lon + 0.01}],
            }
        ]

    assert _check_one_dead_end(way("line")).verdict == VERDICT_GAP
    assert _check_one_dead_end(way("minor_line")).verdict == VERDICT_END
    assert "minor_line" not in PROFILES["power"].osm_line_filter


def test_road_check_asks_only_for_the_classes_of_the_download_script():
    assert "tertiary" not in PROFILES["road"].osm_line_filter
    for cls in ("motorway", "trunk", "primary", "secondary"):
        assert cls in PROFILES["road"].osm_line_filter


# ------------------------------------------------------------- area polygon

AREA = [[(0, 0), (10_000, 0), (6_000, 10_000), (0, 10_000)]]  # slanting east border


def _area_graph():
    stations = [StationInput("S", 5_000, 5_000, "S"), StationInput("T", 5_000, 200, "T")]
    lines = [
        LineInput("cut", [(5_000, 5_000), (5_000, 0)]),  # cut point on the south border
        LineInput("t", [(5_000, 5_000), (5_000, 200)]),  # station T 200 m from that point
        LineInput("x", [(5_000, 5_000), (7_000, 5_000)]),  # dead end 500 m from the slant
        LineInput("n", [(0, 10_000), (0, 9_000), (3_000, 9_000), (5_000, 5_000)]),
    ]
    return build_network(lines, stations, BuildParams(snap_tolerance_m=5, boundary=AREA))


def _latlon_rings():
    return [[to_latlon(x, y) for x, y in ring] for ring in AREA]


def test_boundary_node_on_the_area_border_stays_boundary_next_to_a_station():
    g, rep = _area_graph()
    assert rep.boundary_rule == "area"
    cut = next(n for n, d in g.nodes(data=True) if round(d["y"]) == 0)
    assert g.nodes[cut]["kind"] == "boundary"
    summary = check_dead_ends(
        g, to_latlon, (52, 14, 54, 16), PROFILES["power"], 300.0, fetch=lambda q: []
    )
    c = next(c for c in summary.checks if c.node_id == cut)
    # station T is 200 m away (would be "near_station" without the polygon), OSM shows nothing
    assert c.near_station_id == "T" and c.on_area_boundary and c.verdict == VERDICT_BOUNDARY
    apply_checks(g, summary, boundary_as_source=True)
    assert cut in g and g.nodes[cut]["role"] == "source"


def test_line_leaving_the_area_is_measured_against_the_polygon():
    g, _ = _area_graph()
    x_end = next(n for n, d in g.nodes(data=True) if round(d["x"]) == 7_000)
    assert g.nodes[x_end]["origin"] == "line_end"
    # OSM: the line goes on from the dead end to (9 000, 5 000) – outside the slanting border,
    # but inside the rectangle of the data
    la, lo = to_latlon(7_000, 5_000)
    lb, lob = to_latlon(9_000, 5_000)
    way = {
        "type": "way",
        "id": 7,
        "tags": {"power": "line"},
        "geometry": [{"lat": la, "lon": lo}, {"lat": lb, "lon": lob}],
    }
    extent = (*to_latlon(0, 0), *to_latlon(10_000, 10_000))
    kw = {"radius_m": 300.0, "fetch": lambda q: [way]}
    rect = check_dead_ends(g, to_latlon, extent, PROFILES["power"], **kw)
    poly = check_dead_ends(
        g, to_latlon, extent, PROFILES["power"], area_latlon=_latlon_rings(), **kw
    )
    c_rect = next(c for c in rect.checks if c.node_id == x_end)
    c_poly = next(c for c in poly.checks if c.node_id == x_end)
    assert rect.leaves_rule == "extent" and poly.leaves_rule == "area"
    assert not c_rect.line_leaves_extent and c_rect.verdict == VERDICT_END
    assert c_poly.line_leaves_extent and c_poly.verdict == VERDICT_BOUNDARY


def test_components_left_without_stations_are_dropped_after_the_check():
    # an unnamed station at the end of a line that touches nothing else: OSM says the line
    # continues (gap) -> it becomes a junction -> the component has no station any more
    stations = [StationInput("S", 0, 0, "S")]
    lines = [
        LineInput("a", [(0, 0), (3_000, 0)]),
        LineInput("lone", [(1_000, 3_000), (2_000, 3_000)]),  # two unnamed stations
        LineInput("far", [(0, 0), (-2_000, -2_000)]),
    ]
    g, _ = build_network(lines, stations, BuildParams(snap_tolerance_m=5, boundary_margin_pct=0))
    ends = [n for n, d in g.nodes(data=True) if round(d["y"]) == 3_000]
    assert len(ends) == 2
    elements = []
    for k, n in enumerate(ends):
        lat, lon = to_latlon(g.nodes[n]["x"], g.nodes[n]["y"])
        elements.append(
            {
                "type": "way",
                "id": 100 + k,
                "tags": {"power": "line"},
                "geometry": [{"lat": lat - 0.01, "lon": lon}, {"lat": lat + 0.01, "lon": lon}],
            }
        )
    summary = check_dead_ends(
        g, to_latlon, (52, 14, 54, 16), PROFILES["power"], 300.0, fetch=lambda q: elements
    )
    assert {c.verdict for c in summary.checks if c.node_id in ends} == {VERDICT_GAP}
    apply_checks(g, summary, boundary_as_source=True)
    assert summary.n_stationless_components == 1 and summary.n_stationless_nodes == 2
    assert abs(summary.stationless_length_km - 1.0) < 1e-9
    assert not any(n in g for n in ends)


def test_junction_left_with_two_neighbours_by_the_check_is_contracted():
    # A - J - B and J - X, where X ends 200 m from B (beyond the 5 m snapping): before the check
    # J has three neighbours. near_station joins X to B, J - X becomes a second line J - B, so J
    # has two neighbours and step 7c makes A - B one connection
    stations = [StationInput("A", 0, 0, "A"), StationInput("B", 1000, 0, "B")]
    lines = [
        LineInput("aj", [(0, 0), (500, 500)]),
        LineInput("jb", [(500, 500), (1000, 0)]),
        LineInput("jx", [(500, 500), (1000, 200)]),
    ]
    g, rep = build_network(lines, stations, BuildParams(snap_tolerance_m=5, boundary_margin_pct=0))
    assert rep.n_junction_nodes == 1 and rep.n_unnamed_stations == 1
    summary = _check(g, lambda q: [])
    assert [c.verdict for c in summary.checks] == [VERDICT_NEAR_STATION]
    apply_checks(g, summary, boundary_as_source=True)
    assert summary.n_merged == 1 and summary.n_junctions_contracted == 1
    assert sorted(g.nodes) == ["A", "B"] and g.number_of_edges() == 1
    e = g.edges["A", "B"]
    aj, jx = math.hypot(500, 500), math.hypot(500, 300)
    assert e["n_edges"] == 1 and sorted(e["line_ids"]) == ["aj", "jb", "jx"]
    assert e["length_m"] == pytest.approx(aj + jx)  # J - B: the shorter of jb and jx
    assert e["length_m_sum"] == pytest.approx(2 * aj + jx)


def test_connection_to_the_joined_station_is_dropped_as_a_counted_loop():
    # B - X: a line leaves B and stops 200 m away. near_station joins X to B, so the line would
    # be a loop inside B: dropped (like a line with both ends in one station) and counted
    stations = [StationInput("A", 0, 0, "A"), StationInput("B", 1000, 0, "B")]
    lines = [
        LineInput("ab", [(0, 0), (1000, 0)]),
        LineInput("bx", [(1000, 0), (1000, 200)]),
    ]
    g, _ = build_network(lines, stations, BuildParams(snap_tolerance_m=5, boundary_margin_pct=0))
    summary = _check(g, lambda q: [])
    assert [c.verdict for c in summary.checks] == [VERDICT_NEAR_STATION]
    apply_checks(g, summary, boundary_as_source=True)
    assert (summary.n_station_loops, summary.n_station_loop_lines) == (1, 1)
    assert summary.station_loops_km == pytest.approx(0.2)
    assert sorted(g.nodes) == ["A", "B"] and g.number_of_edges() == 1


# ------------------------------------------------------------- disk cache


def _check(g, fetch, **kw):
    extent = (*to_latlon(-3000, -1000), *to_latlon(4000, 9000))
    return check_dead_ends(g, to_latlon, extent, PROFILES["power"], 300.0, fetch=fetch, **kw)


def test_cache_replays_the_answers_offline_and_asks_only_new_points(tmp_path):
    from netcascade.core.osm_cache import OsmCache

    g, _ = _network()
    elements = _osm_elements(g)
    asked = []

    def live(q):
        asked.append(q.count("around:"))
        return elements

    path = tmp_path / "x_osm_check_cache.json"
    first = _check(g, live, cache=OsmCache(path))
    assert first.n_from_cache == 0 and first.n_queried == 5 and path.is_file()

    def offline(q):
        raise OSError("no internet")

    again = _check(g, offline, cache=OsmCache(path))
    assert again.n_from_cache == 5 and again.n_queried == 0 and not again.error
    assert [c.verdict for c in again.checks] == [c.verdict for c in first.checks]
    assert all(c.from_cache for c in again.checks)
    assert again.cache_dates and len(next(iter(again.cache_dates))) == 10  # YYYY-MM-DD

    # one more dead end: only that point is asked live (2 blocks per point in the query)
    g.add_node("NEW", kind="station", origin="line_end", role="transit", x=-2500.0, y=3000.0)
    g.add_edge("NEW", "A", length_m=1.0, length_m_sum=1.0, weight=1.0, line_ids=[], parts=[])
    asked.clear()
    third = _check(g, live, cache=OsmCache(path))
    assert third.n_from_cache == 5 and third.n_queried == 1 and asked == [2]


def test_cache_refresh_asks_every_point_again(tmp_path):
    from netcascade.core.osm_cache import OsmCache

    g, _ = _network()
    path = tmp_path / "c.json"
    _check(g, lambda q: _osm_elements(g), cache=OsmCache(path))
    fresh = _check(g, lambda q: [], cache=OsmCache(path), refresh=True)
    assert fresh.n_from_cache == 0 and fresh.n_queried == 5
    # the empty answers replaced the cached ones
    assert all(e["elements"] == [] for e in OsmCache(path).entries.values())


def test_cancelled_check_stops_before_the_next_query(tmp_path):
    from netcascade.core.osm_cache import OsmCache

    g, _ = _network()
    shares = []
    calls = []

    def fetch(q):
        calls.append(q)
        return []

    cache = OsmCache(tmp_path / "c.json")
    summary = _check(
        g,
        fetch,
        cache=cache,
        batch=2,
        progress=shares.append,
        cancelled=lambda: len(cache.entries) >= 2,  # "Przerwij" after the first answer was kept
    )
    assert summary.cancelled and len(calls) == 1 and summary.n_queried == 2
    assert shares == [0.0, 1.0]
    assert len(OsmCache(tmp_path / "c.json").entries) == 2  # what was asked is kept


def test_answer_that_comes_after_cancel_is_dropped(tmp_path):
    # "Przerwij" while Overpass is answering: the late answer is not judged, not cached
    from netcascade.core.osm_cache import OsmCache

    g, _ = _network()
    stop = []

    def slow_server(q):
        stop.append(True)  # the user clicks "Przerwij" while this query runs
        return _osm_elements(g)

    path = tmp_path / "c.json"
    summary = _check(g, slow_server, cache=OsmCache(path), batch=2, cancelled=lambda: bool(stop))
    assert summary.cancelled and len(stop) == 1 and summary.n_queried == 0
    assert not summary.servers and not summary.error
    assert all(c.verdict == VERDICT_UNKNOWN for c in summary.checks)  # nothing judged
    assert not path.exists()  # nothing cached


def test_closed_cache_writes_nothing(tmp_path):
    # an abandoned check closes its cache: a late put/save cannot overwrite the next check
    from netcascade.core.osm_cache import OsmCache, point_key

    path = tmp_path / "c.json"
    new = OsmCache(path)
    new.put(point_key("power", 300, 60, 53.0, 15.0), [], "new", "2026-11-08")
    new.save()
    before = path.read_bytes()
    old = OsmCache(tmp_path / "c.json")
    old.close()
    old.put(point_key("power", 300, 60, 53.0, 15.0), [{"id": 1}], "old", "2026-11-08")
    old.save()
    assert (
        path.read_bytes() == before
        and old.entries[point_key("power", 300, 60, 53.0, 15.0)]["source"] == "new"
    )


def test_overpass_fetch_stops_between_mirrors_when_cancelled(monkeypatch, caplog):
    # the abandoned query does not try the next mirror and writes nothing to the log
    import pytest
    from netcascade.core import osm_check

    stop = []

    def failing_urlopen(req, timeout):
        stop.append(req.full_url)  # "Przerwij" while the first mirror is timing out
        raise OSError("504")

    monkeypatch.setattr(osm_check.urllib.request, "urlopen", failing_urlopen)
    answer = {}
    with caplog.at_level("WARNING", logger="NetCascade.osm_check"), pytest.raises(RuntimeError):
        osm_check.overpass_fetch("q", answer=answer, cancelled=lambda: bool(stop))
    assert stop == [osm_check.OVERPASS_URLS[0]] and answer == {} and not caplog.records


def test_cache_finds_a_point_moved_by_a_unit_of_the_6th_decimal(tmp_path):
    from netcascade.core.osm_cache import OsmCache, point_key

    cache = OsmCache(tmp_path / "c.json")
    cache.put(point_key("power", 300, 60, 53.123456, 14.654321), [{"id": 1}], "s", "2026-10-26")
    assert cache.get(point_key("power", 300, 60, 53.123457, 14.654320))["elements"] == [{"id": 1}]
    assert cache.get(point_key("power", 300, 60, 53.123470, 14.654321)) is None  # 1.5 m away
    assert cache.get(point_key("power", 250, 60, 53.123456, 14.654321)) is None  # other radius
