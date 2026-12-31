"""Headless test of the dock panel (``dock_widget.py``) with a fake ``iface``.

Clicks the panel's handlers directly (``_build``, ``_simulate``, ``_check_osm``…) on the real
data: build + failure of a selected input station (layers, groups, log, output files, chart
window), user deleting the network group, OSM check offline, synthetic data button, random
pick then simulate (metadata ``initial_selection``), the capacity model with the wave
slider, the radius around source plants and the junction merge field with the log of
multi-part lines, the map "before" in the failure group and the
plant threshold field, the area polygon filled by itself, the cache of the OSM check and
its background task, "Przerwij" with a fake slow server: the panel is free at
once and the late answer changes nothing, not even a check started right after; the
supply rule unticked – warning before the result, metadata and chart title; "Trasy
przejmują" with stations only; L(0) = 0 counted on the network before the failure;
the chart window with "Z tytułami" and the ZIP export – files in tab order, the log
line, the figures in the window unchanged.
``FakeIface`` stands in for the QGIS interface (message bar, window).

Run with a Python that has PyQGIS: ``python -m pytest tests/test_qgis_runner.py tests/test_qgis_dock.py``
(Windows: OSGeo4W Shell; Linux: ``QT_QPA_PLATFORM=offscreen``). Without PyQGIS the whole file is
skipped. In CI: job "plugin tests (QGIS LTR container)".
"""

import json
import re
import sys
from pathlib import Path

import pytest

qgis = pytest.importorskip("qgis.core")
from qgis.core import QgsCoordinateReferenceSystem, QgsProject, QgsVectorLayer  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
GPKG = ROOT / "data" / "osm" / "zachodniopomorskie_power_raw.gpkg"


class _Bar:
    def __init__(self):
        self.messages = []

    def pushSuccess(self, title, text):  # noqa: N802
        self.messages.append(("success", text))

    def pushWarning(self, title, text):  # noqa: N802
        self.messages.append(("warning", text))


class FakeIface:
    def __init__(self):
        self.bar = _Bar()
        self.window = QMainWindow()

    def messageBar(self):  # noqa: N802
        return self.bar

    def mainWindow(self):  # noqa: N802
        return self.window


def test_dock_build_then_fail_selected_station(app, tmp_path, monkeypatch):
    from netcascade.dock_widget import NetCascadeDock

    gpkg = GPKG
    stations = QgsVectorLayer(f"{gpkg}|layername=nodes", "stacje", "ogr")
    lines = QgsVectorLayer(f"{gpkg}|layername=edges", "linie", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines])
    project.setFileName(str(tmp_path / "test.qgs"))

    dock = NetCascadeDock(FakeIface())
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    assert dock.cb_role.currentField() == "role"
    monkeypatch.setattr(dock, "_show_chart", lambda: None)
    dock._build()
    assert dock.graph is not None and dock.report.n_stations_matched == 147
    assert dock.btn_sim.isEnabled()

    # select Morzyczyn-like hub: the station with the highest degree, in the input layer
    top = max(
        (n for n, d in dock.graph.nodes(data=True) if d["kind"] == "station"),
        key=lambda n: dock.graph.degree(n),
    )
    fid = next(f.id() for f in stations.getFeatures() if str(f["node_id"]) == top)
    stations.selectByIds([fid])
    dock._simulate()
    assert dock.last_result is not None
    assert dock.last_result.scenario.initial_nodes == [top]
    assert (dock.last_folder / "results.gpkg").exists()
    names = {layer.name() for layer in project.mapLayers().values()}
    assert any(n.startswith("Awaria – stan węzłów") for n in names)
    assert any(n.startswith("Sieć – węzły") for n in names)
    assert not any(n.startswith("Sieć – betweenness") for n in names)
    # a ready map before the failure, hidden: one map, one theme
    group = project.layerTreeRoot().children()[0]
    pre = next(c for c in group.children() if c.name().startswith("Przed awarią – betweenness"))
    assert not pre.itemVisibilityChecked()
    vis = [c.name() for c in group.children() if c.itemVisibilityChecked()]
    assert any(n.startswith("Awaria – betweenness") for n in vis)
    root = project.layerTreeRoot()
    net_groups = [g for g in root.children() if g.name() == "NetCascade – sieć"]
    assert net_groups and not net_groups[0].itemVisibilityChecked()  # one map, one theme
    assert root.children()[0].name().startswith("NetCascade – awaria")
    assert root.children()[0].itemVisibilityChecked()
    log = dock.log.toPlainText()
    assert dock.last_after is not None and "punkt odniesienia" in log
    assert "Ranking" not in log and "ranking" not in log  # no station ranking
    assert (
        not list(dock.last_folder.glob("ranking*"))
        and (dock.last_folder / "node_states.csv").exists()
    )
    from netcascade import charts
    from netcascade.dock_widget import ChartDialog

    dlg = ChartDialog(charts.chart_items(dock.graph, dock.last_result, dock.last_after))
    assert (
        dlg.findChild(__import__("qgis.PyQt.QtWidgets", fromlist=["QTabWidget"]).QTabWidget).count()
        == 3
    )

    # the user removes the network group by hand, then builds and simulates again
    for lid in list(dock.net_layer_ids.values()):
        project.removeMapLayer(lid)
    assert dock._net_layers() == {}
    dock._build()
    assert dock.graph is not None and len(dock._net_layers()) == 2
    for lid in list(dock.net_layer_ids.values()):
        project.removeMapLayer(lid)
    stations.selectByIds([fid])
    dock._simulate()
    assert (dock.last_folder / "results.gpkg").exists()
    meta = json.loads((dock.last_folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["supply_rule_status"] == "active" and meta["zero_load"] is None

    # "Trasy przejmują" lists stations only (no junction J… nor boundary node B…)
    gains = [ln for ln in dock.log.toPlainText().splitlines() if "Trasy przejmują" in ln]
    assert gains and not re.search(r"\b[JB]\d{4}\b", gains[-1])

    # the supply rule unticked by accident – the log says,
    # before the result, that nobody is counted as cut; the metadata and the chart say it too
    dock.chk_supply.setChecked(False)
    dock.log.clear()
    stations.selectByIds([fid])
    dock._simulate()
    lines_ = dock.log.toPlainText().splitlines()
    warn = next(i for i, ln in enumerate(lines_) if "reguła źródła jest wyłączona" in ln)
    effect = next(i for i, ln in enumerate(lines_) if ln.split("] ")[-1].startswith("Skutek"))
    assert warn < effect and "nie są liczone" in lines_[effect]
    assert "0 węzłów odciętych" not in dock.log.toPlainText()
    meta = json.loads((dock.last_folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["supply_rule"] is False and meta["supply_rule_status"] == "off"
    assert "nikt nie jest liczony jako odcięty" in meta["supply_rule_note"]
    fig = charts.chart_failure_summary(dock.graph, dock.last_result)
    ax = fig.axes[0]
    assert "reguła źródła wyłączona" in ax.get_title()
    assert any("nikt nie jest liczony jako odcięty" in t.get_text() for t in ax.texts)
    assert "pokazany tylko rozpad" in dock.iface.bar.messages[-1][1]
    dock.chk_supply.setChecked(True)


def test_dock_osm_check_offline(app, tmp_path, monkeypatch):
    from netcascade import runner
    from netcascade.core import osm_check
    from netcascade.dock_widget import NetCascadeDock

    gpkg = GPKG
    stations = QgsVectorLayer(f"{gpkg}|layername=nodes", "stacje2", "ogr")
    lines = QgsVectorLayer(f"{gpkg}|layername=edges", "linie2", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines])
    dock = NetCascadeDock(FakeIface())
    dock.background = False  # the background task has its own test
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    # the lines file has a layer "region": the field fills by itself
    assert dock.cb_region.currentLayer() is not None
    assert dock.cb_region.currentLayer().source().endswith("layername=region")
    assert dock.cb_profile.currentData() == "power" and not dock.btn_check.isEnabled()
    assert dock.sp_snap.value() == 150.0  # power default = raw OSM tolerance
    dock._build()
    assert dock.btn_check.isEnabled() and dock.report.boundary_rule == "area"
    log = dock.log.toPlainText()
    assert "ślepe końce na granicy obszaru (warstwa" in log
    assert "biegnącej wzdłuż granicy): 4 (8 węzłów, 0,6 km)" in log
    # Polish numbers in the log (this test has no plant outlines: 3 023,8 km, not 3 027,0 km)
    assert "Linie: 510/1 065" in log and "długość 3 023,8 km" in log
    # a copy of the seeded cache: the test must not write into data/osm
    cache = tmp_path / "cache.json"
    cache.write_bytes(runner.osm_cache_path(lines).read_bytes())
    monkeypatch.setattr(runner, "osm_cache_path", lambda layer: cache)

    def empty_groups():
        return [
            g
            for g in project.layerTreeRoot().findGroups()
            if g.name() == "NetCascade – sieć" and not g.children()
        ]

    n_empty = len(empty_groups())  # leftovers of the previous test share the project

    # "Odśwież z OSM" with Overpass unreachable: a warning, nothing reclassified, no crash
    monkeypatch.setattr(
        osm_check, "overpass_fetch", lambda q, **kw: (_ for _ in ()).throw(OSError("x"))
    )
    monkeypatch.setattr("netcascade.dock_widget.QMessageBox.warning", lambda *a, **k: None)
    dock.chk_refresh.setChecked(True)
    n_before = dict(dock.graph.nodes(data="kind"))
    dock._check_osm()
    assert dict(dock.graph.nodes(data="kind")) == n_before

    # without refresh: every answer from the cache, offline, dated
    dock.chk_refresh.setChecked(False)
    dock._check_osm()
    log = dock.log.toPlainText()
    assert "Odpowiedzi z pamięci z dnia 26.10.2026, 07.11.2026: 52 końców" in log
    assert "Odpowiedzi na żywo" not in log
    assert "Sieć po kontroli: 154 stacji (w tym 0 bez nazwy), 21 granicznych" in log
    assert "Uwaga: przy" not in log  # OSM shows a line leaving the area at every boundary node
    assert len(dock._net_layers()) == 2
    assert len(empty_groups()) == n_empty  # the old group goes away with its layers on rebuild


def test_dock_osm_check_runs_in_the_background(app, tmp_path, monkeypatch):
    # QgsTask – the panel is locked while the task runs, the graph changes when it ends
    from netcascade import runner
    from netcascade.core import osm_check
    from netcascade.dock_widget import NetCascadeDock
    from qgis.core import QgsApplication

    stations = QgsVectorLayer(f"{GPKG}|layername=nodes", "stacje8", "ogr")
    lines = QgsVectorLayer(f"{GPKG}|layername=edges", "linie8", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines])
    dock = NetCascadeDock(FakeIface())
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    dock._build()
    monkeypatch.setattr(runner, "osm_cache_path", lambda layer: tmp_path / "c.json")
    monkeypatch.setattr(osm_check, "overpass_fetch", lambda q, **kw: [])
    dock._check_osm()
    assert dock.osm_task is not None and not dock.btn_build.isEnabled()
    assert not dock.osm_row.isHidden()
    for _ in range(600):
        QgsApplication.processEvents()
        if dock.osm_task is None:
            break
        dock.osm_task.waitForFinished(50)
    assert dock.osm_task is None and dock.btn_build.isEnabled() and dock.osm_row.isHidden()
    assert "Sieć po kontroli" in dock.log.toPlainText()
    assert (tmp_path / "c.json").is_file()  # the answers were kept in the cache


def _wait_for(task, until, rounds=600):
    """Let the Qt event loop run until ``until()`` is true (the task's ``finished`` is queued)."""
    from qgis.core import QgsApplication

    for _ in range(rounds):
        QgsApplication.processEvents()
        if until():
            return
        task.waitForFinished(50)
    raise AssertionError("background task did not end")


def test_dock_cancel_does_not_wait_for_a_slow_server(app, tmp_path, monkeypatch):
    # "Przerwij" unlocks the panel at once; the query already sent is abandoned and its
    # late answer changes nothing – not the network, not the cache, not the log – and does not
    # overwrite the results of a check started right after the cancel
    import threading
    import time

    from netcascade import runner
    from netcascade.core import osm_check
    from netcascade.dock_widget import NetCascadeDock
    from qgis.core import QgsApplication
    from qgis.PyQt import sip

    stations = QgsVectorLayer(f"{GPKG}|layername=nodes", "stacje9", "ogr")
    lines = QgsVectorLayer(f"{GPKG}|layername=edges", "linie9", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines])
    dock = NetCascadeDock(FakeIface())
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    dock._build()
    cache = tmp_path / "c.json"
    monkeypatch.setattr(runner, "osm_cache_path", lambda layer: cache)
    asked = threading.Event()  # the slow server got the first query
    release = threading.Event()  # ... and answers only when the test says so
    calls = []

    def slow_then_fast(query, answer=None, cancelled=None):
        calls.append(query)
        if len(calls) == 1:  # the first check: the server takes "two minutes"
            asked.set()
            assert release.wait(30)
            # an answer that would change every verdict: a named substation at each point
            pts = re.findall(r"around:[0-9.]+,([0-9.]+),([0-9.]+)", query)
            return [
                {
                    "type": "node",
                    "id": 900 + i,
                    "lat": float(a),
                    "lon": float(o),
                    "tags": {"power": "substation", "name": "SPÓŹNIONA"},
                }
                for i, (a, o) in enumerate(pts)
            ]
        if answer is not None:
            answer["server"] = "fast"
        return []

    monkeypatch.setattr(osm_check, "overpass_fetch", slow_then_fast)
    kinds_before = dict(dock.graph.nodes(data="kind"))
    dock._check_osm()
    old_task = dock.osm_task
    assert asked.wait(30)
    log_len = len(dock.log.toPlainText())

    # 1. "Przerwij": at once, without waiting for the server
    dock._cancel_osm()
    assert dock.osm_task is None and dock.btn_build.isEnabled() and dock.btn_check.isEnabled()
    assert dock.osm_row.isHidden()
    assert (
        dock.log.toPlainText()[log_len:]
        .strip()
        .startswith("Kontrola OSM przerwana – sieć bez zmian.")
    )
    # 2. the network is unchanged, not even in part
    assert dict(dock.graph.nodes(data="kind")) == kinds_before
    assert old_task.abandoned and old_task.isCanceled()

    # 3. a new check right after the cancel runs to its end
    dock._check_osm()
    new_task = dock.osm_task
    assert new_task is not None and new_task is not old_task
    _wait_for(new_task, lambda: dock.osm_task is None)
    log_after_new = dock.log.toPlainText()
    assert "Sieć po kontroli" in log_after_new and "fast" in log_after_new
    kinds_after_new = dict(dock.graph.nodes(data="kind"))
    nodes_after_new = dock.graph.number_of_nodes()
    cache_after_new = cache.read_bytes()

    # the old answer arrives now: ignored (graph, cache file and log as after the new check)
    release.set()
    # QGIS deletes a task once its ``finished`` has run: then the old check is over for good
    for _ in range(600):
        QgsApplication.processEvents()
        if sip.isdeleted(old_task):
            break
        time.sleep(0.05)
    assert sip.isdeleted(old_task)
    assert dict(dock.graph.nodes(data="kind")) == kinds_after_new
    assert dock.graph.number_of_nodes() == nodes_after_new
    assert cache.read_bytes() == cache_after_new
    assert "SPÓŹNIONA" not in cache.read_text(encoding="utf-8")
    assert dock.log.toPlainText() == log_after_new
    assert dock.osm_task is None and dock.btn_build.isEnabled()


def test_dock_synthetic_button(app, monkeypatch):
    from netcascade.dock_widget import NetCascadeDock

    def boom(*args, **kwargs):  # a modal error box would hang the headless run
        raise AssertionError(args[-1])

    monkeypatch.setattr("netcascade.dock_widget.QMessageBox.critical", boom)
    monkeypatch.setattr("netcascade.dock_widget.QMessageBox.warning", boom)
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    dock = NetCascadeDock(FakeIface())
    dock.sp_seed.setValue(5)
    dock._synthetic()
    assert dock.cb_lines.currentLayer().name().startswith("Syntetyczne – linie")
    assert dock.cb_stations.currentLayer().name().startswith("Syntetyczne – stacje")
    assert dock.cb_role.currentField() == "role"
    dock._build()
    assert dock.graph is not None and dock.report.n_stations_matched == 40


def test_dock_random_pick_then_simulate(app, tmp_path, monkeypatch):
    import json

    from netcascade.dock_widget import NetCascadeDock

    def boom(*args, **kwargs):  # a modal box would hang the headless run
        raise AssertionError(args[-1])

    monkeypatch.setattr("netcascade.dock_widget.QMessageBox.critical", boom)
    monkeypatch.setattr("netcascade.dock_widget.QMessageBox.warning", boom)
    gpkg = GPKG
    stations = QgsVectorLayer(f"{gpkg}|layername=nodes", "stacje3", "ogr")
    lines = QgsVectorLayer(f"{gpkg}|layername=edges", "linie3", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines])
    project.setFileName(str(tmp_path / "test.qgs"))
    dock = NetCascadeDock(FakeIface())
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    monkeypatch.setattr(dock, "_show_chart", lambda: None)
    assert not dock.btn_rand.isEnabled()
    dock._build()
    assert dock.btn_rand.isEnabled()

    dock.sp_rand_n.setValue(3)
    dock.sp_rand_seed.setValue(7)
    dock._random_pick()
    picked = dock.random_pick["node_ids"]
    assert len(picked) == 3
    assert all(dock.graph.nodes[n]["kind"] == "station" for n in picked)
    net = dock._net_layers()["net_nodes"]
    assert sorted(str(f["node_id"]) for f in net.selectedFeatures()) == picked
    assert sorted(dock._selected_node_ids()) == picked

    dock._random_pick()  # same seed, same stations
    assert dock.random_pick["node_ids"] == picked

    dock._simulate()
    assert sorted(dock.last_result.scenario.initial_nodes) == picked
    meta = json.loads((dock.last_folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["initial_selection"]["mode"] == "random"
    assert meta["initial_selection"]["seed"] == 7 and meta["initial_selection"]["n"] == 3

    # more than the pool: all supplied stations are drawn, with a note in the log
    dock.sp_rand_n.setValue(10_000)
    dock._random_pick()
    assert len(dock.random_pick["node_ids"]) == dock.random_pick["pool"]
    assert "wylosowano wszystkie" in dock.log.toPlainText()


def charts_title(fig) -> str:
    """Title of a chart figure: its suptitle, else the title of its first axes."""
    sup = fig._suptitle.get_text() if fig._suptitle is not None else ""
    return sup or fig.axes[0].get_title()


def test_dock_capacity_mode_waves(app, tmp_path, monkeypatch):
    import json

    from netcascade.core import cascade
    from netcascade.dock_widget import NetCascadeDock

    def boom(*args, **kwargs):  # a modal box would hang the headless run
        raise AssertionError(args[-1])

    monkeypatch.setattr("netcascade.dock_widget.QMessageBox.critical", boom)
    monkeypatch.setattr("netcascade.dock_widget.QMessageBox.warning", boom)
    gpkg = GPKG
    stations = QgsVectorLayer(f"{gpkg}|layername=nodes", "stacje4", "ogr")
    lines = QgsVectorLayer(f"{gpkg}|layername=edges", "linie4", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines])
    project.setFileName(str(tmp_path / "test.qgs"))
    dock = NetCascadeDock(FakeIface())
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    monkeypatch.setattr(dock, "_show_chart", lambda: None)
    assert not dock.box_cap.isVisibleTo(dock)
    dock.cb_mode.setCurrentIndex(dock.cb_mode.findData(cascade.MODE_CAPACITY))
    assert dock.box_cap.isVisibleTo(dock)
    assert "od źródeł" in dock.lbl_flow.text()  # power profile -> flow from sources to stations
    dock._build()
    top = max(
        (n for n, d in dock.graph.nodes(data=True) if d["kind"] == "station"),
        key=lambda n: dock.graph.nodes[n]["bc"],
    )
    net = dock._net_layers()["net_nodes"]
    net.selectByIds([f.id() for f in net.getFeatures() if str(f["node_id"]) == top])
    dock.sp_alpha.setValue(0.2)
    dock._simulate()
    res = dock.last_result
    assert res.scenario.mode == cascade.MODE_CAPACITY
    assert res.scenario.flow == cascade.FLOW_SOURCES_TO_STATIONS and res.n_steps >= 1
    assert dock.box_wave.isEnabled() and dock.sl_wave.maximum() == res.n_steps
    assert "fala 1:" in dock.log.toPlainText()
    # L(0) = 0 counted on the network before the failure, with the station's own lines
    zero = cascade.zero_load_counts(res)
    assert f"przed awarią {zero['zero_load']} z {zero['connections']} połączeń" in (
        dock.log.toPlainText().replace("\xa0", " ")
    )

    layers = dock._state_layers()
    edges = layers["state_edges"]

    def states():
        return [f["state"] for f in edges.getFeatures()]

    final = states()
    assert "overload_off" in final
    dock.sl_wave.setValue(
        0
    )  # back to the initial failure only: no line switched off by overload yet
    assert "overload_off" not in states() and "overloaded" in states()
    assert {f["wave"] for f in edges.getFeatures()} == {0}
    dock.sl_wave.setValue(res.n_steps)
    assert states() == final

    folder = dock.last_folder
    assert (folder / "waves.csv").exists() and (folder / "edge_states.csv").exists()
    assert (folder / "figures" / "waves.png").exists()
    meta = json.loads((folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["scenario"]["alpha"] == 0.2 and meta["n_waves"] == res.n_steps

    from netcascade import charts

    assert charts.chart_waves(dock.graph, res) is not None

    # the chart window – four tabs, "Z tytułami" and "Eksportuj wykresy do ZIP…"
    import zipfile

    NetCascadeDock._show_chart(dock)  # the instance's _show_chart is switched off above
    dlg = dock.chart_dialog
    assert [dlg.tabs.tabText(i) for i in range(dlg.tabs.count())] == [
        "Skutki awarii",
        "Fale kaskady",
        "Betweenness przed i po",
        "Closeness przed i po",
    ]
    assert dlg.chk_titles.isChecked() and dlg.btn_export.text() == "Eksportuj wykresy do ZIP…"
    assert dlg.default_zip() == folder / f"{folder.name}_wykresy.zip"
    shown = [charts_title(f) for f in dlg.figures]
    asked = {}

    def save_as(parent, caption, start, filters):
        asked["start"] = start
        return asked["answer"], filters

    monkeypatch.setattr("netcascade.dock_widget.QFileDialog.getSaveFileName", save_as)
    for titles, name in ((False, "bez"), (True, "z")):
        asked["answer"] = str(tmp_path / name)  # without ".zip": the panel adds it
        dlg.chk_titles.setChecked(titles)
        dock.log.clear()
        dlg.btn_export.click()
        path = tmp_path / f"{name}.zip"
        assert asked["start"] == str(dlg.default_zip())
        with zipfile.ZipFile(path) as zf:
            assert zf.namelist() == [
                f"{i}_{stem}.{ext}"
                for i, stem in enumerate(
                    ("skutki_awarii", "fale_kaskady", "betweenness", "closeness"), 1
                )
                for ext in ("png", "svg")
            ]
        how = "z tytułami" if titles else "bez tytułów"
        assert f"Zapisano wykresy ({how}): {path}" in dock.log.toPlainText()
        # the figures in the window stay as they were (export draws new ones)
        assert [charts_title(f) for f in dlg.figures] == shown and all(shown)
    dlg.close()
    # the output folder keeps the charts with titles
    assert (folder / "figures" / "summary.png").exists()
    # degrade: lines stay, the network settles or oscillates
    dock.cb_overload.setCurrentIndex(dock.cb_overload.findData(cascade.OVERLOAD_DEGRADE))
    net.selectByIds([f.id() for f in net.getFeatures() if str(f["node_id"]) == top])
    dock._simulate()
    assert dock.last_result.scenario.overload == cascade.OVERLOAD_DEGRADE
    assert (
        dock.last_result.final_metrics()["n_edges_failed"] == res.steps[0].metrics["n_edges_failed"]
    )


def test_dock_source_buffer_field(app, tmp_path, monkeypatch):
    # step 0: radius field next to "Obrysy elektrowni", default 0 m from the profile;
    # the value goes to the log and to run_metadata.json; "wyłączony" turns the step off
    from netcascade.dock_widget import NetCascadeDock

    gpkg = GPKG
    stations = QgsVectorLayer(f"{gpkg}|layername=nodes", "stacje5", "ogr")
    lines = QgsVectorLayer(f"{gpkg}|layername=edges", "linie5", "ogr")
    areas = QgsVectorLayer(f"{gpkg}|layername=plant_areas", "plant_areas", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines, areas])
    project.setFileName(str(tmp_path / "test.qgs"))
    dock = NetCascadeDock(FakeIface())
    monkeypatch.setattr(dock, "_show_chart", lambda: None)
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    dock.cb_areas.setLayer(areas)
    assert dock.sp_buffer.value() == 0.0  # profile "energia"
    dock._build()
    log = dock.log.toPlainText()
    assert "Bufor wokół elektrowni-źródeł: 0 m" in log and "Obrysy: 4 z 4" in log
    assert "Elektrownia Dolna Odra: wchłonięte" in log and "OSM0113" in log
    assert "OSM0054" not in {a["station_id"] for a in dock.report.absorbed}

    dock.sp_buffer.setValue(50)
    dock._build()
    assert "Bufor wokół elektrowni-źródeł: 50 m" in dock.log.toPlainText()
    assert dock.params.source_buffer_m == 50.0
    assert "OSM0054" in {a["station_id"] for a in dock.report.absorbed}  # GPZ Dolna Odra, 32 m
    fid = next(f.id() for f in stations.getFeatures() if str(f["node_id"]) == "OSM0006")
    stations.selectByIds([fid])
    dock._simulate()
    meta = json.loads((dock.last_folder / "run_metadata.json").read_text(encoding="utf-8"))
    assert meta["build_params"]["source_buffer_m"] == 50.0
    assert meta["plant_areas_layer"] == "plant_areas"
    assert any(a["station_id"] == "OSM0054" for a in meta["build_report"]["absorbed"])

    dock.sp_buffer.setValue(-1)  # special value "wyłączony"
    assert dock.sp_buffer.text() == "wyłączony"
    dock._build()
    assert dock.params.source_buffer_m is None and dock.report.absorbed == []
    assert "Bufor wokół elektrowni-źródeł: wyłączony" in dock.log.toPlainText()
    dock.cb_profile.setCurrentIndex(dock.cb_profile.findData("road"))
    assert dock.sp_buffer.text() == "wyłączony"  # roads: no source plants buffer


def test_dock_junction_merge_field(app, tmp_path, monkeypatch):
    # step 7b: "Scalanie węzłów skrzyżowania" – off for power, 60 m for roads; the
    # value and the counts go to the log and to run_metadata.json; field "merged" in the layer
    from netcascade.dock_widget import NetCascadeDock

    stations = QgsVectorLayer(f"{GPKG}|layername=nodes", "stacje6", "ogr")
    lines = QgsVectorLayer(f"{GPKG}|layername=edges", "linie6", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines])
    project.setFileName(str(tmp_path / "test.qgs"))
    dock = NetCascadeDock(FakeIface())
    monkeypatch.setattr(dock, "_show_chart", lambda: None)
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    assert dock.sp_merge.text() == "wyłączone"  # profile "energia"
    dock._build()
    assert dock.params.junction_merge_m is None
    assert "Scalanie węzłów skrzyżowania: wyłączone." in dock.log.toPlainText()
    assert "Linie wieloczęściowe: 0" in dock.log.toPlainText()
    dock.cb_profile.setCurrentIndex(dock.cb_profile.findData("road"))
    assert dock.sp_merge.value() == 60.0
    dock.sp_merge.setValue(200)  # on the power data: some short connections are contracted
    dock._build()
    r = dock.report
    assert dock.params.junction_merge_m == 200.0 and r.n_merge_groups > 0
    assert "Scalanie węzłów skrzyżowania (połączenia ≤ 200 m)" in dock.log.toPlainText()
    net = dock._net_layers()["net_nodes"]
    merged = [f["merged"] for f in net.getFeatures() if f["merged"]]
    # step 9 drops components without stations after 7b: their merged nodes go too
    assert 0 < len(merged) <= r.n_merge_groups and r.n_stationless_components > 0
    dock.cb_profile.setCurrentIndex(dock.cb_profile.findData("power"))
    assert dock.sp_merge.text() == "wyłączone"


def test_dock_min_plant_output_field(app, tmp_path, monkeypatch):
    # "Minimalna moc elektrowni-źródła [MW]", default 10 MW as in the download script;
    # the value used by the OSM check, the panel value and the script value go to run_metadata.json
    from netcascade.core import osm_check
    from netcascade.dock_widget import NetCascadeDock

    stations = QgsVectorLayer(f"{GPKG}|layername=nodes", "stacje7", "ogr")
    lines = QgsVectorLayer(f"{GPKG}|layername=edges", "linie7", "ogr")
    project = QgsProject.instance()
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:2180"))
    project.addMapLayers([stations, lines])
    project.setFileName(str(tmp_path / "test.qgs"))
    dock = NetCascadeDock(FakeIface())
    monkeypatch.setattr(dock, "_show_chart", lambda: None)
    dock.cb_lines.setLayer(lines)
    dock.cb_stations.setLayer(stations)
    assert dock.sp_plant_mw.value() == 10.0 and dock.sp_plant_mw.isEnabled()
    dock._build()
    log = dock.log.toPlainText()
    assert "Próg mocy elektrowni-źródła: 10,0 MW" in log
    assert "nadane skryptem pobierania z progiem 10,0 MW" in log and "Uwaga: próg" not in log
    assert dock.script_plant_mw == 10.0 and dock.osm_check_mw is None

    # a different value: the panel says so (the station layer keeps the roles of the script)
    dock.sp_plant_mw.setValue(50)
    dock._build()
    assert "Uwaga: próg w panelu (50,0 MW)" in dock.log.toPlainText()
    assert "--min-plant-mw 50" in dock.log.toPlainText()
    seen = []

    def fake_check(graph, crs, profile, radius_m=None, fetch=None, min_plant_mw=10.0, **kw):
        seen.append(min_plant_mw)
        return osm_check.CheckSummary(min_plant_mw=min_plant_mw)

    monkeypatch.setattr("netcascade.dock_widget.runner.check_dead_ends_osm", fake_check)
    dock.background = False  # the background task has its own test
    dock._check_osm()
    assert seen == [50.0] and dock.osm_check_mw == 50.0
    assert "Elektrownia znaleziona w OSM jest źródłem od 50,0 MW" in dock.log.toPlainText()
    fid = next(f.id() for f in stations.getFeatures() if str(f["node_id"]) == "OSM0006")
    stations.selectByIds([fid])
    dock._simulate()
    meta = json.loads((dock.last_folder / "run_metadata.json").read_text(encoding="utf-8"))
    mw = meta["min_source_plant_mw"]
    assert (mw["panel"], mw["osm_check"], mw["station_layer_script"]) == (50.0, 50.0, 10.0)

    # roads have no plants: the field is disabled
    dock.cb_profile.setCurrentIndex(dock.cb_profile.findData("road"))
    assert not dock.sp_plant_mw.isEnabled()
    dock.cb_profile.setCurrentIndex(dock.cb_profile.findData("power"))
    assert dock.sp_plant_mw.isEnabled()
