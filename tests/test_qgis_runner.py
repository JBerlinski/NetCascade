"""Headless test of the QGIS bridge (``runner.py``) on the real zachodniopomorskie power network.

Uses ``data/osm/zachodniopomorskie_power_raw.gpkg`` (raw OpenStreetMap, 224 stations, 1065
lines; snapping tolerance 150 m = default of the "energia" profile): reading layers,
building, control numbers of the build and of the failure of Morzyczyn (with the area polygon
``region`` and with the fallback strip), the same after the OSM check replayed from
the disk cache seeded with the saved Overpass answers, layers and output
files (GPKG read back, metadata), OSM check with a fake Overpass, synthetic layers, choice of
the role field by content, the before/after values of a failure, failure measure
layers and their styles (colour only, triangle on top, Blues classes, decimal comma, one legend
for the values before and after a failure), titles and series of the charts of
Morzyczyn and Dunowo.

Run with a Python that has PyQGIS: ``python -m pytest tests/test_qgis_runner.py tests/test_qgis_dock.py``
(Windows: OSGeo4W Shell; Linux: ``QT_QPA_PLATFORM=offscreen``). Without PyQGIS the whole file is
skipped. In CI: job "plugin tests (QGIS LTR container)".
"""

import csv
import json
import sys
from pathlib import Path

import pytest

qgis = pytest.importorskip("qgis.core")
from qgis.core import NULL, QgsCoordinateReferenceSystem, QgsVectorLayer  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from netcascade import runner  # noqa: E402
from netcascade.core.builder import BuildParams  # noqa: E402
from netcascade.core.profiles import PROFILES  # noqa: E402

GPKG = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw.gpkg"
#: disk cache of the OSM check next to that file, seeded from the saved run of 26.10
OSM_CACHE = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw_osm_check_cache.json"
#: defaults of the "energia" profile: snapping 150 m for raw OSM
RAW = BuildParams(
    snap_tolerance_m=PROFILES["power"].snap_tolerance_m,
    source_buffer_m=PROFILES["power"].source_buffer_m,  # 0 m = the plant outline
)


def _stations_with_outlines(stations, crs):
    """Station records with the plant outlines of layer plant_areas, as the panel reads them."""
    areas = QgsVectorLayer(f"{GPKG}|layername=plant_areas", "plant_areas", "ogr")
    recs = runner.read_stations(stations, runner.pick_role_field(stations), crs)
    runner.attach_outlines(recs, areas, crs)
    return recs


def _area_params(crs):
    """RAW with the area polygon of layer ``region``, as the panel fills it by itself."""
    region = runner.region_layer_of(QgsVectorLayer(f"{GPKG}|layername=edges", "edges", "ogr"))
    assert region is not None and region.featureCount() == 1
    return BuildParams(
        snap_tolerance_m=RAW.snap_tolerance_m,
        source_buffer_m=RAW.source_buffer_m,
        boundary=runner.read_area(region, crs),
    )


def _layers():
    nodes = QgsVectorLayer(f"{GPKG}|layername=nodes", "nodes", "ogr")
    edges = QgsVectorLayer(f"{GPKG}|layername=edges", "edges", "ogr")
    assert nodes.isValid() and edges.isValid()
    return nodes, edges


def test_build_and_single_failure(app, tmp_path):
    stations, lines = _layers()
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    line_recs = runner.read_lines(lines, crs)
    station_recs = runner.read_stations(stations, "role", crs)
    assert len(line_recs) == 1065 and len(station_recs) == 224
    assert sum(s.is_source for s in station_recs) == 4  # power=plant with >= 10 MW
    params = RAW
    graph, report = runner.build(line_recs, station_recs, params)
    assert report.n_stations_matched == 147 and report.n_lines_used == 510
    assert report.n_boundary_nodes > 0 and report.n_junction_nodes > 0

    net = runner.network_layers(graph, crs)
    assert net["net_nodes"].featureCount() == graph.number_of_nodes()
    assert net["net_edges"].featureCount() == graph.number_of_edges()

    # fail the station with the highest degree
    top = max(graph.nodes, key=lambda n: (graph.nodes[n]["kind"] == "station", graph.degree(n)))
    result = runner.simulate(graph, [top])
    assert result.node_state[top]["failed"] is True
    state = runner.state_layers(graph, result, crs)
    codes = {f["state"] for f in state["state_nodes"].getFeatures()}
    assert "initial" in codes and "ok" in codes

    folder = runner.output_folder(tmp_path, [top])
    written = runner.save_outputs(
        folder, {**net, **state}, graph, result, report, params, {"test": True}
    )
    names = {p.name for p in written}
    assert {"results.gpkg", "node_states.csv", "run_metadata.json", "summary.png"} <= names
    meta = json.loads((folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["initial_nodes"] == [top] and meta["build_report"]["n_stations_matched"] == 147
    back = QgsVectorLayer(f"{folder / 'results.gpkg'}|layername=state_nodes", "x", "ogr")
    assert back.isValid() and back.featureCount() == graph.number_of_nodes()


def test_osm_check_with_fake_overpass(app):
    from netcascade.core import osm_check
    from netcascade.core.profiles import PROFILES

    stations, lines = _layers()
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    graph, report = runner.build(
        runner.read_lines(lines, crs), runner.read_stations(stations, "role", crs), RAW
    )
    ends = osm_check.dead_ends(graph)
    assert len(ends) == report.n_boundary_nodes + report.n_unnamed_stations > 0

    # fake OSM: a substation 100 m east of the first unnamed station that has no graph station
    # nearby (one that has is joined to it before OSM is asked), nothing elsewhere
    checks0 = runner.check_dead_ends_osm(graph, crs, PROFILES["power"], fetch=lambda q: [])
    c0 = next(
        c
        for c in checks0.checks
        if graph.nodes[c.node_id]["kind"] == "station" and not c.near_station_id
    )
    first = c0.node_id
    fake = [
        {
            "type": "node",
            "id": 1,
            "lat": c0.lat,
            "lon": c0.lon + 0.0015,
            "tags": {"power": "substation", "name": "GPZ Test"},
        }
    ]
    summary = runner.check_dead_ends_osm(graph, crs, PROFILES["power"], fetch=lambda q: fake)
    c = next(c for c in summary.checks if c.node_id == first)
    assert c.verdict == "station" and c.osm_name == "GPZ Test" and 80 < c.osm_dist_m < 120
    assert osm_check.apply_checks(graph, summary, True) >= 1
    assert graph.nodes[first]["name"] == "GPZ Test"
    net = runner.network_layers(graph, crs)
    row = next(f for f in net["net_nodes"].getFeatures() if f["node_id"] == first)
    assert row["osm_check"] == "station" and row["name"] == "GPZ Test"


def test_synthetic_layers(app):
    from netcascade.core.synthetic import SyntheticParams

    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    layers = runner.synthetic_layers(SyntheticParams(seed=3), crs)
    assert layers["syn_stations"].featureCount() == 40
    assert layers["syn_lines"].featureCount() > 40
    graph, report = runner.build(
        runner.read_lines(layers["syn_lines"], crs),
        runner.read_stations(layers["syn_stations"], "role", crs),
        BuildParams(),
    )
    assert report.n_stations_matched == 40 and report.n_components == 1


def test_role_field_is_picked_by_content(app):
    layer = QgsVectorLayer(
        "Point?crs=EPSG:2180&field=role:string&field=join_power:string", "st", "memory"
    )
    from qgis.core import QgsFeature, QgsGeometry, QgsPointXY

    feats = []
    for role, jp in (("transit", "substation"), ("transit", "plant"), ("transit", "substation")):
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(0, 0)))
        f.setAttributes([role, jp])
        feats.append(f)
    layer.dataProvider().addFeatures(feats)
    assert runner.pick_role_field(layer) == "join_power"  # "role" is transit everywhere
    stations, _ = _layers()
    assert runner.pick_role_field(stations) == "role"  # our GPKG: role = source for plants


def test_raw_osm_control_numbers(app):
    # control numbers before the OSM check:
    # defaults of the "energia" profile with the plant outlines (buffer 0 m) and the
    # area polygon (boundary nodes on the border)
    st, ln = _layers()
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    stations = _stations_with_outlines(st, crs)
    graph, r = runner.build(runner.read_lines(ln, crs), stations, _area_params(crs))
    assert (r.n_lines_used, r.n_lines, r.n_stations_matched, r.n_stations) == (509, 1065, 147, 224)
    assert r.boundary_rule == "area" and r.n_ends_on_boundary == 29
    assert (r.n_station_nodes, r.n_unnamed_stations, r.n_boundary_nodes) == (174, 27, 21)
    # step 7c: 24 junctions left with two neighbours by step 6 (114 → 90, 356 → 332)
    assert (r.n_junction_nodes, r.n_edges, r.n_components, r.n_sources) == (90, 332, 4, 25)
    assert r.n_junctions_contracted_simple == 24
    assert (r.n_stationless_components, r.n_stationless_nodes) == (4, 8)  # the "islands"
    assert abs(r.total_length_km - 3027.0) < 0.1
    assert sorted(a["station_id"] for a in r.absorbed) == ["OSM0050", "OSM0112", "OSM0113"]
    plants = {"OSM0007", "OSM0008", "OSM0144", "OSM0162"}  # all four sources >= 10 MW
    assert all(graph.nodes[p]["role"] == "source" for p in plants)
    mz = next(n for n, d in graph.nodes(data=True) if "Morzyczyn" in (d.get("name") or ""))
    result = runner.simulate(graph, [mz])
    m = result.final_metrics()
    assert int(m["n_nodes_cut"]) == 4 and int(m["n_components"]) == 8
    assert len(runner.cut_station_names(graph, result)) == 4

    # fallback without the polygon: 4 % strip along the rectangle; step 9 drops the islands
    graph, r = runner.build(runner.read_lines(ln, crs), stations, RAW)
    assert r.boundary_rule == "margin" and r.boundary_margin_pct == 0.04
    assert (r.n_station_nodes, r.n_unnamed_stations, r.n_boundary_nodes) == (179, 32, 14)
    assert (r.n_edges, r.n_components, r.n_sources) == (331, 3, 18)
    assert (r.n_stationless_components, r.n_stationless_nodes) == (3, 6)


def test_centrality_layers_and_outputs(app, tmp_path):
    stations, lines = _layers()
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    params = RAW
    graph, report = runner.build(
        runner.read_lines(lines, crs), runner.read_stations(stations, "role", crs), RAW
    )
    cent = runner.annotate_centrality(graph)
    assert not cent.approximate and all("bc" in d for _, d in graph.nodes(data=True))
    assert all("bc_rank" not in d for _, d in graph.nodes(data=True))  # no ranking
    net = runner.network_layers(graph, crs)
    # no map of the intact network's measures: only next to the values after a failure
    assert set(net) == {"net_nodes", "net_edges"}
    assert not {"bc", "bc_rank", "closeness"} & set(net["net_nodes"].fields().names())
    mz = next(n for n, d in graph.nodes(data=True) if "Morzyczyn" in (d.get("name") or ""))
    result = runner.simulate(graph, [mz])
    after = runner.failure_centrality(graph, result)
    assert mz not in after.betweenness
    state = runner.state_layers(graph, result, crs, after)
    row = next(f for f in state["state_nodes"].getFeatures() if f["node_id"] == mz)
    assert row["bc_before"] == graph.nodes[mz]["bc"] and row["bc_after"] in (None, NULL)
    deltas = [f["bc_delta"] for f in state["state_nodes"].getFeatures() if f["bc_delta"]]
    assert max(deltas) > 0
    folder = runner.output_folder(tmp_path, [mz])
    written = runner.save_outputs(
        folder, {**net, **state}, graph, result, report, params, {}, after
    )
    names = {p.name for p in written}
    assert "betweenness.png" in names and not any(n.startswith("ranking") for n in names)
    with (folder / "node_states.csv").open(encoding="utf-8") as fh:
        rows = {r["node_id"]: r for r in csv.DictReader(fh)}
    assert float(rows[mz]["bc_before"]) == graph.nodes[mz]["bc"] and rows[mz]["bc_after"] == ""
    meta = json.loads((folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert "station_ranking" not in meta["centrality"]


def test_failure_measure_layers_and_solid_edges(app, tmp_path):
    stations, lines = _layers()
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    params = RAW
    graph, report = runner.build(
        runner.read_lines(lines, crs), runner.read_stations(stations, "role", crs), RAW
    )
    runner.annotate_centrality(graph)
    mz = next(n for n, d in graph.nodes(data=True) if "Morzyczyn" in (d.get("name") or ""))
    result = runner.simulate(graph, [mz])
    after = runner.failure_centrality(graph, result)
    layers = runner.state_layers(graph, result, crs, after)
    for key, field in (("state_bc", "bc_after"), ("state_cc", "cc_after")):
        lay = layers[key]
        assert lay.renderer().type() == "graduatedSymbol"
        assert lay.renderer().classAttribute() == field
        sizes = {round(r.symbol().size(), 2) for r in lay.renderer().ranges()}
        assert len(sizes) == 1  # colour only, constant size
        assert mz not in {f["node_id"] for f in lay.getFeatures()}
        assert not any(name.endswith("_rank") for name in lay.fields().names())
    # closeness of cut stations drops; edges are solid lines only
    cut = runner.cut_station_names(graph, result)
    assert cut
    edge_r = layers["state_edges"].renderer()
    assert all(c.symbol().symbolLayer(0).penStyle() == 1 for c in edge_r.categories())  # SolidLine
    node_r = layers["state_nodes"].renderer()
    drawn = {c.value() for c in node_r.categories() if c.renderState()}
    assert drawn == {"initial", "cut", "nosource", "boundary"}
    tri = next(c for c in node_r.categories() if c.value() == "initial")
    from qgis.core import Qgis

    assert tri.symbol().symbolLayer(0).shape() == Qgis.MarkerShape.Triangle
    order = [f["sym"] for f in layers["state_nodes"].getFeatures()]
    assert order[-1] == "initial"  # drawn last = on top
    syms = set(order)
    assert {"initial", "cut", "boundary"} <= syms
    # measure layers: supplied stations only, one Blues ramp, Polish decimal comma
    states = {f["state"] for f in layers["state_bc"].getFeatures()}
    assert states == {"ok"}
    from netcascade.styles import BLUES_5

    colours = [r.symbol().color().name() for r in layers["state_bc"].renderer().ranges()]
    assert colours == BLUES_5
    assert "," in layers["state_bc"].renderer().ranges()[0].label()
    # one legend before/after: Jenks on the values of the intact network's stations
    # and of the supplied stations after the failure together
    from qgis.core import QgsClassificationJenks

    before = [d["bc"] for _, d in graph.nodes(data=True) if d["kind"] == "station"]
    both = sorted(before + [f["bc_after"] for f in layers["state_bc"].getFeatures()])
    expected = [(c.lowerBound(), c.upperBound()) for c in QgsClassificationJenks().classes(both, 5)]
    ranges = layers["state_bc"].renderer().ranges()
    assert [(r.lowerValue(), r.upperValue()) for r in ranges] == expected
    assert ranges[0].lowerValue() == min(both) and ranges[-1].upperValue() == max(both)
    assert max(before) > max(f["bc_after"] for f in layers["state_bc"].getFeatures())  # Morzyczyn
    # a ready map "before" with the same legend: every station of the intact network,
    # field bc_before, the same class limits and colours as the map "after"
    pre = layers["state_bc_before"]
    assert pre.featureCount() == sum(1 for _, d in graph.nodes(data=True) if d["kind"] == "station")
    assert pre.fields().names() == ["node_id", "name", "bc_before"]
    assert mz in {
        f["node_id"] for f in pre.getFeatures()
    }  # the failed station is on the map before
    pre_r = pre.renderer()
    assert pre_r.classAttribute() == "bc_before"
    assert [(r.lowerValue(), r.upperValue()) for r in pre_r.ranges()] == expected
    assert [r.label() for r in pre_r.ranges()] == [r.label() for r in ranges]
    assert [r.symbol().color().name() for r in pre_r.ranges()] == BLUES_5
    assert layers["state_cc_before"].renderer().classAttribute() == "cc_before"
    cc_limits = [(r.lowerValue(), r.upperValue()) for r in layers["state_cc"].renderer().ranges()]
    assert [
        (r.lowerValue(), r.upperValue()) for r in layers["state_cc_before"].renderer().ranges()
    ] == cc_limits
    folder = runner.output_folder(tmp_path, [mz])
    written = runner.save_outputs(folder, layers, graph, result, report, params, {}, after)
    assert {"betweenness.png", "closeness.png"} <= {p.name for p in written}
    meta = json.loads((folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["legend_classes"]["state_bc"] == [list(e) for e in expected]
    assert meta["legend_classes"]["state_bc_before"] == meta["legend_classes"]["state_bc"]
    assert meta["legend_classes"]["state_cc_before"] == meta["legend_classes"]["state_cc"]
    assert (
        "*_before" in meta["legend_classes"]["rule"]
        and len(meta["legend_classes"]["state_cc"]) == 5
    )


def test_raw_osm_control_numbers_after_saved_osm_check(app):
    # the OSM check read from the disk cache (seeded with the saved run of 26.10; Overpass
    # is never asked): control numbers after the check
    from netcascade.core import osm_check
    from netcascade.core.osm_cache import OsmCache

    st, ln = _layers()
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    params = _area_params(crs)
    graph, _ = runner.build(runner.read_lines(ln, crs), _stations_with_outlines(st, crs), params)
    assert runner.osm_cache_path(ln) == OSM_CACHE and OSM_CACHE.is_file()

    def offline(q):
        raise AssertionError("Overpass must not be asked: every dead end is in the cache")

    summary = runner.check_dead_ends_osm(
        graph,
        crs,
        PROFILES["power"],
        fetch=offline,
        area_rings=params.boundary,
        cache=OsmCache(OSM_CACHE),
    )
    verdicts = {
        v: summary.count(v)
        for v in (
            osm_check.VERDICT_NEAR_STATION,
            osm_check.VERDICT_STATION,
            osm_check.VERDICT_BOUNDARY,
            osm_check.VERDICT_GAP,
            osm_check.VERDICT_END,
            osm_check.VERDICT_UNKNOWN,
        )
    }
    assert len(summary.checks) == 48 and summary.n_from_cache == 48 and summary.n_queried == 0
    assert summary.cache_dates == {"2026-10-26", "2026-11-07"}
    assert list(verdicts.values()) == [20, 4, 21, 3, 0, 0]
    # OSM shows a line leaving the area at every boundary node on the border
    assert all(c.line_leaves_extent for c in summary.checks if c.on_area_boundary)
    assert osm_check.apply_checks(graph, summary, params.boundary_as_source) == 27
    kinds = [d["kind"] for _, d in graph.nodes(data=True)]
    assert (kinds.count("station"), kinds.count("boundary"), kinds.count("junction")) == (
        151,
        21,
        85,
    )
    # 8 more junctions with two neighbours after the verdicts (117 → 85 with step 7c of the
    # build, 341 → 306 connections); 10 connections of dead ends to the station they were joined
    # to became loops inside it (20 lines, 4.4 km) – dropped, now counted
    assert summary.n_junctions_contracted == 8
    assert (summary.n_station_loops, summary.n_station_loop_lines) == (10, 20)
    assert abs(summary.station_loops_km - 4.4) < 0.05
    assert graph.number_of_edges() == 306 and summary.n_stationless_components == 0
    assert sum(1 for _, d in graph.nodes(data=True) if d["role"] == "source") == 25
    for name, stations_cut, nodes_cut in (("Morzyczyn", 3, 3), ("Dunowo", 4, 4)):
        node = next(n for n, d in graph.nodes(data=True) if name in (d.get("name") or ""))
        result = runner.simulate(graph, [node])
        assert len(runner.cut_station_names(graph, result)) == stations_cut
        assert int(result.final_metrics()["n_nodes_cut"]) == nodes_cut
    # failure of every station separately: stations cut, summed
    total = sum(
        len(runner.cut_station_names(graph, runner.simulate(graph, [n])))
        for n, d in graph.nodes(data=True)
        if d["kind"] == "station"
    )
    assert total == 62


def _graph_after_saved_osm_check():
    """The raw network built with the panel defaults, after the OSM check from the disk cache."""
    from netcascade.core import osm_check
    from netcascade.core.osm_cache import OsmCache

    st, ln = _layers()
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    params = _area_params(crs)
    graph, report = runner.build(
        runner.read_lines(ln, crs), _stations_with_outlines(st, crs), params
    )

    def offline(q):
        raise AssertionError("Overpass must not be asked: every dead end is in the cache")

    summary = runner.check_dead_ends_osm(
        graph,
        crs,
        PROFILES["power"],
        fetch=offline,
        area_rings=params.boundary,
        cache=OsmCache(OSM_CACHE),
    )
    osm_check.apply_checks(graph, summary, params.boundary_as_source)
    runner.annotate_centrality(graph)
    return graph, report, params


def test_dunowo_after_saved_osm_check(app, tmp_path):
    # OSM check from the cache. Dunowo topological: 4 stations cut, 8 components, S = 0,899;
    # capacity α = 0,2: 1 wave, 4 lines switched off, 9 stations cut, 12 components, S = 0,856
    from netcascade import charts, runner_utils
    from netcascade.core import cascade

    graph, report, params = _graph_after_saved_osm_check()
    node = next(n for n, d in graph.nodes(data=True) if "Dunowo" in (d.get("name") or ""))
    topo = runner.simulate(graph, [node])
    m = topo.final_metrics()
    assert len(runner.cut_station_names(graph, topo)) == 4
    assert (int(m["n_components"]), round(m["S"], 3)) == (8, 0.899)
    cap = runner.simulate(
        graph, [node], mode=cascade.MODE_CAPACITY, alpha=0.2, flow=PROFILES["power"].flow
    )
    m = cap.final_metrics()
    assert cap.n_steps == 1 and len(cap.steps[1].failed_edges) == 4
    assert len(runner.cut_station_names(graph, cap)) == 9
    assert (int(m["n_components"]), round(m["S"], 3)) == (12, 0.856)
    # L(0) = 0 on the network before the failure: 36 of 306 connections, none of
    # them goes with the initial failure of Dunowo itself
    assert cascade.zero_load_counts(cap) == {
        "connections": 306,
        "zero_load": 36,
        "zero_load_initial": 0,
        "zero_load_off": 2,
    }
    # "Trasy przejmują" – stations only
    for result in (topo, cap):
        after = runner.failure_centrality(graph, result)
        rows = runner_utils.top_changes(graph, after, 10)
        assert rows and all(graph.nodes[n]["kind"] == "station" for n, _, _ in rows)
        assert all(a > b for _, b, a in rows)
        labels = [
            t.get_text()
            for t in charts.chart_betweenness_change(graph, result, after).axes[0].get_yticklabels()
        ]
        assert len(labels) == len(rows)
        assert not any("rozgałęzienie" in t or "węzeł graniczny" in t for t in labels)
    after = runner.failure_centrality(graph, cap)
    names = [graph.nodes[n]["name"] for n, _, _ in runner_utils.top_changes(graph, after, 2)]
    assert "Żydowce" in names[0] and "Gościno" in names[1]
    # metadata: the zero-load counts and the status of the supply rule
    folder = tmp_path / "out"
    layers = runner.state_layers(graph, cap, QgsCoordinateReferenceSystem("EPSG:2180"), after)
    runner.save_outputs(folder, layers, graph, cap, report, params, {}, after)
    meta = json.loads((folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["zero_load"]["zero_load"] == 36 and meta["zero_load"]["connections"] == 306
    assert meta["build_report"]["n_junctions_contracted_simple"] == 24
    assert meta["supply_rule_status"] == "active" and meta["supply_rule_note"] is None


def test_charts_of_morzyczyn_and_dunowo_after_saved_osm_check(app, tmp_path):
    # titles by the pattern "<what>: awaria <station> (<model>, α = …, <mode>)", waves in two
    # panels (Morzyczyn α = 0,2: 10 connections with the station, then 58, 3, 5, 3 by overload;
    # 3 → 44 stations cut), full station names on the axes
    from netcascade import charts, ui_text
    from netcascade.core import cascade

    graph, _, _ = _graph_after_saved_osm_check()

    def node_of(name):
        return next(n for n, d in graph.nodes(data=True) if name in (d.get("name") or ""))

    def title(ax):
        # betweenness / closeness: the title is the figure's (suptitle)
        t = ax.get_title() or ax.figure._suptitle.get_text()
        return t.replace("\n", " ")

    cap = runner.simulate(
        graph,
        [node_of("Morzyczyn")],
        mode=cascade.MODE_CAPACITY,
        alpha=0.2,
        flow=PROFILES["power"].flow,
    )
    assert title(charts.chart_failure_summary(graph, cap).axes[0]) == (
        "Liczba stacji według stanu po awarii: "
        "awaria Morzyczyn 400/220/110 kV (pojemnościowy, α = 0,2, wyłączanie)"
    )
    assert charts.wave_series(graph, cap) == (
        [0, 1, 2, 3, 4],
        [10, 58, 3, 5, 3],
        [3, 44, 44, 44, 44],
    )
    after = runner.failure_centrality(graph, cap)
    bc = charts.chart_betweenness_change(graph, cap, after).axes[0]
    assert not bc.axison and bc.texts[0].get_text() == ui_text.CHART_NO_BC_GAIN
    cc = charts.chart_closeness_change(graph, cap, after).axes[0]
    assert title(cc) == (
        "Closeness przed i po awarii [1/km] – 10 stacji o największym spadku: "
        "awaria Morzyczyn 400/220/110 kV (pojemnościowy, α = 0,2, wyłączanie)"
    )
    labels = [t.get_text() for t in cc.get_yticklabels()]
    assert len(labels) == 10 and not any(t.endswith("…") or "Stacja" in t for t in labels)

    topo = runner.simulate(graph, [node_of("Dunowo")])
    assert title(charts.chart_failure_summary(graph, topo).axes[0]) == (
        "Liczba stacji według stanu po awarii: awaria Dunowo 400/220/110 kV (topologiczny)"
    )
    after = runner.failure_centrality(graph, topo)
    bc = charts.chart_betweenness_change(graph, topo, after).axes[0]
    assert title(bc) == (
        "Betweenness przed i po awarii – 10 stacji o największym wzroście: "
        "awaria Dunowo 400/220/110 kV (topologiczny)"
    )
    assert "110/15kV Gościno" in [t.get_text() for t in bc.get_yticklabels()]
    paths = charts.save(charts.chart_closeness_change(graph, topo, after), tmp_path / "cc")
    assert all(p.stat().st_size > 0 for p in paths)


def test_plant_outlines_and_source_buffer(app):
    # step 0: outlines of the plants from layer plant_areas, matched by node_id
    st, ln = _layers()
    areas = QgsVectorLayer(f"{GPKG}|layername=plant_areas", "plant_areas", "ogr")
    crs = QgsCoordinateReferenceSystem("EPSG:2180")
    stations = runner.read_stations(st, "role", crs)
    got = runner.attach_outlines(stations, areas, crs)
    sources = {s.id for s in stations if s.is_source}
    assert len(got) == areas.featureCount() == 34 and sources <= set(got)
    params = BuildParams(snap_tolerance_m=150.0, source_buffer_m=0.0)
    graph, report = runner.build(runner.read_lines(ln, crs), stations, params)
    # with a 0 m buffer every source plant is a node of the graph, with its own role
    assert sources <= set(graph) and all(graph.nodes[s]["role"] == "source" for s in sources)
    assert report.sources_without_outline == []
    dolna_odra = graph.nodes["OSM0008"]
    assert "OSM0113" in dolna_odra["absorbed"] and "OSM0113" not in graph
    net = runner.network_layers(graph, crs)
    row = next(f for f in net["net_nodes"].getFeatures() if f["node_id"] == "OSM0008")
    assert "OSM0113" in row["absorbed"]
