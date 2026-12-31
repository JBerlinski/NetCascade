"""The NetCascade dock panel: build the network, pick a station, simulate its failure.

This is the only file with widgets. It keeps the state of one session (the built graph, the
last result) and calls ``runner.py`` for every piece of work. What each control does:

Group "1. Zbuduj sieć z danych"
    *Rodzaj sieci* → ``_profile_changed`` (profile defaults, ``core/profiles.py``).
    *Warstwa linii / stacji*, *Pole roli* (auto-picked by ``runner.pick_role_field``),
    *Obrysy elektrowni* and *Promień wokół elektrowni* (step 0 of the builder),
    *Minimalna moc elektrowni-źródła [MW]* (default 10 MW; used by the OSM check, compared in the
    log with the threshold of the download script read from the GeoPackage),
    three tolerances, *Scalanie węzłów skrzyżowania* (step 7b of the builder) and the
    checkbox "węzły graniczne = źródła" → ``BuildParams``.
    **Zbuduj sieć** → ``_build``: read layers → ``runner.build`` → log of the build report →
    ``_replace_net_layers`` (reference betweenness / closeness, group *NetCascade – sieć*).
    **Sprawdź końce linii w OSM** → ``_check_osm`` (``core/osm_check.py``; changes the graph,
    then redraws the network layers). **Wygeneruj dane syntetyczne** → ``_synthetic``.

Group "2. Awaria wybranej stacji"
    *Model* (topologiczny / pojemnościowy) → ``_mode_changed`` shows α, "Przeciążone
    połączenie", "Limit fal" and the flow label for the capacity model.
    **Wylosuj** → ``_random_pick`` (selects n random supplied stations in *Sieć – węzły*).
    *reguła źródła* checkbox → ``Scenario.supply_rule``; unticked (or no source in the network):
    the log says before the result that nobody is counted as cut.
    **Symuluj awarię** → ``_simulate``: selected stations → ``runner.simulate`` → log (zero-load
    connections of the network before the failure; "Trasy przejmują" – stations only) → betweenness
    after the failure → layers (group *NetCascade – awaria: …*: state, measures after the failure
    and the hidden maps *Przed awarią – …* with the same legend) → files → chart window.
    **Pokaż wykres** → ``_show_chart`` (window ``ChartDialog``: tabs + "Z tytułami" and
    "Eksportuj wykresy do ZIP…"); **Otwórz folder wyników** → ``_open_folder``;
    slider *Pokaż stan po fali* (capacity model) → ``_wave_changed`` → ``runner.show_wave``.

Log
    Every message goes through ``_say``: the text box in the panel *and* the QGIS message log
    (tab NetCascade, via ``plugin._QgisLogHandler``). Rule of the project: nothing the plugin
    does to the data is silent.

The panel stores only layer *ids* (``net_layer_ids``, ``state_layer_ids``) and checks that a
layer still exists before using it, so a user deleting layers by hand breaks nothing.
"""

from __future__ import annotations

import logging
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from qgis.core import QgsApplication, QgsMapLayerProxyModel, QgsProject, QgsVectorLayer
from qgis.gui import QgsFieldComboBox, QgsMapLayerComboBox
from qgis.PyQt.QtCore import Qt, pyqtSlot
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDockWidget,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from netcascade import charts, runner, runner_utils, styles, ui_text
from netcascade.core import cascade, osm_check
from netcascade.core.builder import BOUNDARY_TOLERANCE_M, BuildParams
from netcascade.core.centrality import EXACT_LIMIT, SAMPLE_K
from netcascade.core.osm_cache import OsmCache
from netcascade.core.profiles import MIN_SOURCE_PLANT_MW, PROFILES, NetworkProfile
from netcascade.core.synthetic import SyntheticParams

logger = logging.getLogger("NetCascade")
num = runner_utils.fmt_pl  # Polish numbers in the log: "3 027,6"


def _pl_date(iso: str) -> str:
    """'2026-10-26' → '26.10.2026' (dates in the log)."""
    parts = iso[:10].split("-")
    return ".".join(reversed(parts)) if len(parts) == 3 else iso


def _days_old(iso: str) -> int | None:
    """Age in days of an Overpass ``timestamp_osm_base`` ('2026-07-24T11:04:51Z'); None if unknown."""
    try:
        when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return (datetime.now(timezone.utc) - when).days  # noqa: UP017 – QGIS with Python < 3.11


def _duration(seconds: float) -> str:
    """Rough duration for a message: '40 s', '6 min', '2,5 h'."""
    if seconds < 90:
        return f"{num(seconds)} s"
    if seconds < 5400:
        return f"{num(seconds / 60)} min"
    return f"{num(seconds / 3600, 1)} h"


class ChartDialog(QDialog):
    """The chart window "NetCascade – skutki awarii": one tab per chart, ZIP export below.

    ``items``: ``charts.chart_items`` (order of the tabs). The tabs show ``item.make(True)``.
    Under the tabs: "Z tytułami" and "Eksportuj wykresy do ZIP…" – the export draws
    every chart anew (``charts.export_zip``), so the figures in the tabs never change.
    ``folder``: output folder of the failure (default place and name of the ZIP); ``say``: log
    of the panel ("Zapisano wykresy (z tytułami / bez tytułów): …").
    """

    def __init__(self, items: list, parent=None, folder: Path | None = None, say=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(ui_text.CHART_WINDOW_TITLE)
        self.resize(820, 560)
        try:
            from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as Canvas
        except ImportError:
            from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as Canvas
        self.items = items
        self.folder = folder
        self.say = say or (lambda text: None)
        self.figures = [it.make(True) for it in items]
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        for it, fig in zip(items, self.figures, strict=True):
            self.tabs.addTab(Canvas(fig), it.tab)
        lay.addWidget(self.tabs)
        row = QHBoxLayout()
        self.chk_titles = QCheckBox(ui_text.CHART_WITH_TITLES)
        self.chk_titles.setChecked(True)
        self.chk_titles.setToolTip(ui_text.TIP_CHART_WITH_TITLES)
        self.btn_export = QPushButton(ui_text.CHART_EXPORT_BUTTON)
        self.btn_export.clicked.connect(self._export)
        row.addWidget(self.chk_titles)
        row.addStretch(1)
        row.addWidget(self.btn_export)
        lay.addLayout(row)

    def default_zip(self) -> Path:
        """``<output folder>/<output folder name>_wykresy.zip`` (no folder: the home folder)."""
        if self.folder is None:
            return Path.home() / ui_text.CHART_EXPORT_FILE.format(folder="NetCascade")
        return self.folder / ui_text.CHART_EXPORT_FILE.format(folder=self.folder.name)

    def _export(self) -> None:
        """Ask where to save, write the ZIP, say it in the log (nothing silent)."""
        path, _ = QFileDialog.getSaveFileName(
            self, ui_text.CHART_EXPORT_DIALOG, str(self.default_zip()), ui_text.CHART_EXPORT_FILTER
        )
        if not path:
            return
        path = Path(path)
        if path.suffix.lower() != ".zip":
            path = path.with_name(path.name + ".zip")
        titles = self.chk_titles.isChecked()
        try:
            charts.export_zip(self.items, path, titles)
        except Exception as exc:  # disk full, no rights … – say it, keep the window
            msg = ui_text.MSG_CHARTS_SAVE_FAILED.format(path=path, error=exc)
            self.say(msg)
            QMessageBox.critical(self, ui_text.PLUGIN_NAME, msg)
            return
        self.say(ui_text.MSG_CHARTS_SAVED.format(how=ui_text.CHART_EXPORT_HOW[titles], path=path))


def _absorbed_label(a: dict) -> str:
    """Log label of one absorbed object: id, name (or kind) and where it lies."""
    where = "w obrysie" if a["in_outline"] else f"{num(a['dist_m'])} m od obrysu"
    return f"{a['station_id']} {a['name'] or a['power']} ({where})"


class NetCascadeDock(QDockWidget):
    """Main panel: 1) build network, 2) simulate failure of selected station(s).

    Session state: ``graph`` (the built network, changed by the OSM check), ``report`` and
    ``params`` (build report and tolerances, for the metadata),
    ``last_result`` / ``last_after`` / ``last_folder`` (the last failure),
    ``random_pick`` (the last draw of "Wylosuj").
    """

    def __init__(self, iface) -> None:
        super().__init__(ui_text.PANEL_TITLE)
        self.iface = iface
        self.setObjectName("NetCascadeDock")
        self.graph = None
        self.report = None
        self.params: BuildParams | None = None
        #: ids of the network layers added to the project (the user may delete them)
        self.net_layer_ids: dict[str, str] = {}
        self.last_result = None
        self.last_after = None
        self.last_folder: Path | None = None
        #: the chart window opened last (``ChartDialog``; tests reach the export through it)
        self.chart_dialog = None
        #: name of the plant outline layer used by the last build (step 0)
        self.plant_areas_name: str | None = None
        #: name of the area polygon layer used by the last build (None = fallback strip)
        self.region_name: str | None = None
        #: the running OSM check (``runner.OsmCheckTask``) or None; ``background`` = False runs the
        #: check in the main thread (tests)
        self.osm_task = None
        self.background = True
        #: state layers of the last simulation (the wave slider rewrites them)
        self.state_layer_ids: dict[str, str] = {}
        self.station_layer_name = ""
        #: the last random draw: {"n", "seed", "pool", "node_ids"}; the selection may change afterwards
        self.random_pick: dict | None = None
        #: plant threshold [MW] used by the last OSM check (None = no check since the build) and the
        #: one the download script used for the stations layer (None = unknown)
        self.osm_check_mw: float | None = None
        self.script_plant_mw: float | None = None
        self._build_ui()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        """Create the widgets of both groups, the log and the model note (see module docstring)."""
        root = QWidget()
        lay = QVBoxLayout(root)

        g1 = QGroupBox("1. Zbuduj sieć z danych")
        f1 = QFormLayout(g1)
        self.cb_profile = QComboBox()
        for key in PROFILES:
            self.cb_profile.addItem(ui_text.PROFILE_LABELS[key], key)
        self.cb_profile.setToolTip(
            "Decyduje, czego szukać w OpenStreetMap przy kontroli końców linii (stacje i linie "
            "elektroenergetyczne albo miasta i drogi) i jakie są domyślne tolerancje. Model grafu jest ten sam."
        )
        self.cb_profile.currentIndexChanged.connect(self._profile_changed)
        self.cb_lines = QgsMapLayerComboBox()
        self.cb_lines.setFilters(QgsMapLayerProxyModel.LineLayer)
        self.cb_stations = QgsMapLayerComboBox()
        self.cb_stations.setFilters(
            QgsMapLayerProxyModel.PointLayer | QgsMapLayerProxyModel.PolygonLayer
        )
        self.cb_areas = QgsMapLayerComboBox()
        self.cb_areas.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        self.cb_areas.setAllowEmptyLayer(True)
        self.cb_areas.setLayer(None)
        self.cb_areas.setToolTip(ui_text.TIP_PLANT_AREAS)
        self.sp_buffer = QDoubleSpinBox()
        self.sp_buffer.setRange(-1.0, 5000.0)  # -1 = step 0 off (special value text)
        self.sp_buffer.setDecimals(0)
        self.sp_buffer.setSpecialValueText(ui_text.SOURCE_BUFFER_OFF)
        self.sp_buffer.setSuffix(" m")
        self.sp_buffer.setToolTip(ui_text.TIP_SOURCE_BUFFER)
        self._set_buffer(PROFILES["power"].source_buffer_m)
        self.sp_merge = QDoubleSpinBox()
        self.sp_merge.setRange(-1.0, 1000.0)  # -1 = step 7b off (special value text)
        self.sp_merge.setDecimals(0)
        self.sp_merge.setSpecialValueText(ui_text.JUNCTION_MERGE_OFF)
        self.sp_merge.setSuffix(" m")
        self.sp_merge.setToolTip(ui_text.TIP_JUNCTION_MERGE)
        self._set_merge(PROFILES["power"].junction_merge_m)
        self.sp_plant_mw = QDoubleSpinBox()
        self.sp_plant_mw.setRange(0.0, 100_000.0)
        self.sp_plant_mw.setDecimals(1)
        self.sp_plant_mw.setValue(MIN_SOURCE_PLANT_MW)
        self.sp_plant_mw.setSuffix(" MW")
        self.sp_plant_mw.setToolTip(ui_text.TIP_MIN_PLANT_MW)
        self.cb_role = QgsFieldComboBox()
        self.cb_role.setAllowEmptyFieldName(True)
        self.cb_stations.layerChanged.connect(self._stations_changed)
        self.sp_snap = QDoubleSpinBox()
        self.sp_snap.setRange(0.0, 100000.0)
        self.sp_snap.setValue(PROFILES["power"].snap_tolerance_m)
        self.sp_snap.setSuffix(" m")
        self.sp_snap.setToolTip(
            "Koniec linii bliżej niż tyle od stacji jest do niej przyciągany. Domyślnie dla energii 150 m (surowe OSM: linia kończy się na bramce stacji, a punkt stacji to środek jej obszaru); dane poprawione ręcznie: 5–50 m."
        )
        self.sp_gap = QDoubleSpinBox()
        self.sp_gap.setRange(0.0, 1000.0)
        self.sp_gap.setValue(30.0)
        self.sp_gap.setSuffix(" m")
        self.sp_gap.setToolTip(
            "Koniec linii bliżej niż tyle od końca albo od środka innej linii jest do niej dołączany "
            "(szczeliny digitalizacji, niezanodowane odgałęzienia typu T)."
        )
        self.cb_region = QgsMapLayerComboBox()
        self.cb_region.setFilters(QgsMapLayerProxyModel.PolygonLayer)
        self.cb_region.setAllowEmptyLayer(True)
        self.cb_region.setLayer(None)
        self.cb_region.setToolTip(
            ui_text.TIP_REGION.format(tol=runner_utils.fmt_g(BOUNDARY_TOLERANCE_M))
        )
        self.cb_lines.layerChanged.connect(self._lines_changed)
        self.sp_margin = QDoubleSpinBox()
        self.sp_margin.setRange(0.0, 50.0)
        self.sp_margin.setValue(4.0)
        self.sp_margin.setSuffix(" %")
        self.sp_margin.setToolTip(ui_text.TIP_MARGIN)
        self.chk_boundary = QCheckBox("węzły graniczne = zasilanie z zewnątrz (źródła)")
        self.chk_boundary.setChecked(True)
        self.btn_build = QPushButton("Zbuduj sieć")
        self.btn_build.setStyleSheet("font-weight: bold; padding: 5px;")
        self.btn_build.clicked.connect(self._build)
        self.btn_check = QPushButton("Sprawdź końce linii w OSM")
        self.btn_check.setEnabled(False)
        self.btn_check.setToolTip(
            "Dla każdego węzła granicznego i stacji bez nazwy pyta OpenStreetMap (Overpass), co tam jest: "
            "stacja → węzeł dostaje nazwę; linia wychodząca poza obszar → węzeł graniczny; linia biegnie dalej → "
            "rozgałęzienie linii; nic → stacja bez nazwy. Wnioski trafiają prosto do warstwy „Sieć – węzły”. "
            "Wymaga internetu. Dane © OpenStreetMap contributors (ODbL)."
        )
        self.btn_check.clicked.connect(self._check_osm)
        self.chk_refresh = QCheckBox(ui_text.LABEL_OSM_REFRESH)
        self.chk_refresh.setToolTip(ui_text.TIP_OSM_REFRESH)
        self.osm_bar = QProgressBar()
        self.osm_bar.setRange(0, 100)
        self.btn_cancel = QPushButton(ui_text.LABEL_OSM_CANCEL)
        self.btn_cancel.clicked.connect(self._cancel_osm)
        self.osm_row = QWidget()
        osm_row = QHBoxLayout(self.osm_row)
        osm_row.setContentsMargins(0, 0, 0, 0)
        osm_row.addWidget(self.osm_bar, 1)
        osm_row.addWidget(self.btn_cancel)
        self.osm_row.setVisible(False)
        self.sp_seed = QSpinBox()
        self.sp_seed.setRange(0, 999_999)
        self.sp_seed.setValue(1)
        self.sp_seed.setToolTip("Ziarno losowania: ten sam seed = ta sama sieć.")
        self.btn_synth = QPushButton("Wygeneruj dane syntetyczne")
        self.btn_synth.setToolTip(
            "Tworzy fikcyjną sieć (stacje + linie) jako warstwy w projekcie i ustawia je w polach powyżej. "
            "Do testów wtyczki bez danych rzeczywistych."
        )
        self.btn_synth.clicked.connect(self._synthetic)
        synth_row = QHBoxLayout()
        synth_row.addWidget(QLabel("seed"))
        synth_row.addWidget(self.sp_seed)
        synth_row.addWidget(self.btn_synth, 1)
        f1.addRow("Rodzaj sieci", self.cb_profile)
        f1.addRow("Warstwa linii", self.cb_lines)
        f1.addRow("Warstwa stacji", self.cb_stations)
        f1.addRow("Pole roli (źródła)", self.cb_role)
        f1.addRow(ui_text.LABEL_PLANT_AREAS, self.cb_areas)
        f1.addRow(ui_text.LABEL_SOURCE_BUFFER, self.sp_buffer)
        f1.addRow(ui_text.LABEL_MIN_PLANT_MW, self.sp_plant_mw)
        f1.addRow("Tolerancja przyciągania do stacji", self.sp_snap)
        f1.addRow("Tolerancja łączenia końców linii", self.sp_gap)
        f1.addRow(ui_text.LABEL_REGION, self.cb_region)
        f1.addRow(ui_text.LABEL_MARGIN, self.sp_margin)
        f1.addRow(ui_text.LABEL_JUNCTION_MERGE, self.sp_merge)
        f1.addRow(self.chk_boundary)
        f1.addRow(self.btn_build)
        f1.addRow(self.btn_check)
        f1.addRow(self.chk_refresh)
        f1.addRow(self.osm_row)
        f1.addRow(synth_row)
        lay.addWidget(g1)

        g2 = QGroupBox("2. Awaria wybranej stacji")
        self.cb_mode = QComboBox()
        for key in cascade.MODES:
            self.cb_mode.addItem(ui_text.MODE_LABELS[key], key)
        self.cb_mode.currentIndexChanged.connect(self._mode_changed)
        self.box_cap = QWidget()
        fc = QFormLayout(self.box_cap)
        fc.setContentsMargins(0, 0, 0, 0)
        self.sp_alpha = QDoubleSpinBox()
        self.sp_alpha.setRange(0.0, 10.0)
        self.sp_alpha.setSingleStep(0.05)
        self.sp_alpha.setDecimals(2)
        self.sp_alpha.setValue(0.2)
        self.sp_alpha.setToolTip(ui_text.TIP_ALPHA)
        self.cb_overload = QComboBox()
        for key in cascade.OVERLOAD_ACTIONS:
            self.cb_overload.addItem(ui_text.OVERLOAD_LABELS[key], key)
        self.cb_overload.setToolTip(ui_text.TIP_OVERLOAD)
        self.sp_max_waves = QSpinBox()
        self.sp_max_waves.setRange(1, 500)
        self.sp_max_waves.setValue(50)
        self.sp_max_waves.setToolTip(
            "Po tylu falach symulacja się zatrzymuje, nawet jeśli kaskada trwa."
        )
        self.lbl_flow = QLabel()
        self.lbl_flow.setWordWrap(True)
        self.lbl_flow.setToolTip(
            "Między kim płyną trasy, z których liczone jest obciążenie połączeń. Ustawia to "
            "„Rodzaj sieci” w kroku 1. Trasy zawsze najkrótsze po długości linii (km)."
        )
        fc.addRow("α (zapas pojemności)", self.sp_alpha)
        fc.addRow("Przeciążone połączenie", self.cb_overload)
        fc.addRow("Limit fal", self.sp_max_waves)
        fc.addRow("Przepływ", self.lbl_flow)
        v2 = QVBoxLayout(g2)
        hint = QLabel(
            "Zaznacz stację (lub kilka) na mapie w warstwie „Sieć – węzły” albo w warstwie stacji, potem kliknij Symuluj."
        )
        hint.setWordWrap(True)
        self.chk_supply = QCheckBox(
            "reguła źródła: stacja bez połączenia z elektrownią / węzłem granicznym jest odcięta"
        )
        self.chk_supply.setChecked(True)
        self.sp_rand_n = QSpinBox()
        self.sp_rand_n.setRange(1, 10_000)
        self.sp_rand_n.setValue(1)
        self.sp_rand_n.setSuffix(" stacji")
        self.sp_rand_seed = QSpinBox()
        self.sp_rand_seed.setRange(0, 999_999)
        self.sp_rand_seed.setValue(42)
        self.sp_rand_seed.setToolTip(
            "Ziarno losowania: ten sam seed na tej samej sieci = te same stacje."
        )
        self.btn_rand = QPushButton("Wylosuj")
        self.btn_rand.setEnabled(False)
        self.btn_rand.setToolTip(ui_text.TIP_RANDOM_PICK)
        self.btn_rand.clicked.connect(self._random_pick)
        rand_row = QHBoxLayout()
        rand_row.addWidget(QLabel("albo losuj"))
        rand_row.addWidget(self.sp_rand_n)
        rand_row.addWidget(QLabel("seed"))
        rand_row.addWidget(self.sp_rand_seed)
        rand_row.addWidget(self.btn_rand, 1)
        self.btn_sim = QPushButton("Symuluj awarię")
        self.btn_sim.setStyleSheet("font-weight: bold; padding: 5px;")
        self.btn_sim.setEnabled(False)
        self.btn_sim.clicked.connect(self._simulate)
        row = QHBoxLayout()
        self.btn_chart = QPushButton("Pokaż wykres")
        self.btn_chart.setEnabled(False)
        self.btn_chart.clicked.connect(self._show_chart)
        self.btn_folder = QPushButton("Otwórz folder wyników")
        self.btn_folder.setEnabled(False)
        self.btn_folder.clicked.connect(self._open_folder)
        row.addWidget(self.btn_chart)
        row.addWidget(self.btn_folder)
        self.sl_wave = QSlider(Qt.Horizontal)
        self.sl_wave.setRange(0, 0)
        self.sl_wave.setPageStep(1)
        self.sl_wave.setToolTip(ui_text.TIP_WAVE)
        self.sl_wave.valueChanged.connect(self._wave_changed)
        self.lbl_wave = QLabel("fala –")
        self.box_wave = QWidget()
        wave_row = QHBoxLayout(self.box_wave)
        wave_row.setContentsMargins(0, 0, 0, 0)
        wave_row.addWidget(QLabel("Pokaż stan po fali"))
        wave_row.addWidget(self.sl_wave, 1)
        wave_row.addWidget(self.lbl_wave)
        self.box_wave.setEnabled(False)
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Model"))
        mode_row.addWidget(self.cb_mode, 1)
        v2.addLayout(mode_row)
        v2.addWidget(self.box_cap)
        v2.addWidget(hint)
        v2.addLayout(rand_row)
        v2.addWidget(self.chk_supply)
        v2.addWidget(self.btn_sim)
        v2.addLayout(row)
        v2.addWidget(self.box_wave)
        lay.addWidget(g2)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(160)
        lay.addWidget(self.log)
        note = QLabel(ui_text.MODEL_DISCLAIMER)
        note.setWordWrap(True)
        note.setStyleSheet("color: #555; font-size: 10px;")
        lay.addWidget(note)
        lay.addStretch(1)
        self.setWidget(root)
        self._stations_changed(self.cb_stations.currentLayer())
        self._lines_changed(self.cb_lines.currentLayer())
        self._mode_changed(0)

    # ------------------------------------------------------------------ helpers

    def _profile(self) -> NetworkProfile:
        """Return the profile chosen in "Rodzaj sieci"."""
        return PROFILES[self.cb_profile.currentData() or "power"]

    def _set_buffer(self, value: float | None) -> None:
        """Show the radius around source plants; ``None`` (step 0 off) is the special value -1."""
        self.sp_buffer.setValue(-1.0 if value is None else value)

    def _buffer(self) -> float | None:
        """Return the radius around source plants from the panel (``None`` = off)."""
        return None if self.sp_buffer.value() < 0 else self.sp_buffer.value()

    def _set_merge(self, value: float | None) -> None:
        """Show the junction merge tolerance; ``None`` (step 7b off) is the special value -1."""
        self.sp_merge.setValue(-1.0 if value is None else value)

    def _merge(self) -> float | None:
        """Return the junction merge tolerance from the panel (``None`` = off)."""
        return None if self.sp_merge.value() < 0 else self.sp_merge.value()

    def _profile_changed(self, _index: int) -> None:
        """Apply the profile defaults: snapping, radius around plants, junction merge, boundary checkbox, OSM button, flow."""
        prof = self._profile()
        self.sp_snap.setValue(prof.snap_tolerance_m)
        self._set_buffer(prof.source_buffer_m)
        self._set_merge(prof.junction_merge_m)
        self.sp_plant_mw.setEnabled(prof.key == "power")  # only the power network has plants
        self.chk_boundary.setChecked(prof.boundary_as_source)
        self.btn_check.setEnabled(self.graph is not None and prof.supports_osm_check)
        self._mode_changed(0)

    def _mode(self) -> str:
        """Return the model chosen in "Model" (``topological`` / ``capacity``)."""
        return self.cb_mode.currentData() or cascade.MODE_TOPOLOGICAL

    def _mode_changed(self, _index: int) -> None:
        """Show the capacity settings only for the capacity model; update the flow label."""
        cap = self._mode() == cascade.MODE_CAPACITY
        self.box_cap.setVisible(cap)
        self.lbl_flow.setText(ui_text.FLOW_LABELS[self._profile().flow])

    def _state_layers(self) -> dict[str, QgsVectorLayer]:
        """Failure layers of the last simulation that still exist in the project."""
        out = {}
        for key, lid in self.state_layer_ids.items():
            layer = QgsProject.instance().mapLayer(lid)
            if layer is not None:
                out[key] = layer
        return out

    def _wave_changed(self, step: int) -> None:
        """Slider moved: rewrite the state layers for wave ``step`` (capacity model only)."""
        if self.last_result is None or not runner.is_capacity(self.last_result):
            return
        self.lbl_wave.setText(f"{step} / {self.last_result.n_steps}")
        runner.show_wave(self._state_layers(), self.graph, self.last_result, step)

    def _stations_changed(self, layer) -> None:
        """List the fields of a new stations layer and pre-select the one that marks power plants."""
        self.cb_role.setLayer(layer)
        field = runner.pick_role_field(layer) if layer is not None else None
        if field:
            self.cb_role.setField(field)

    def _lines_changed(self, layer) -> None:
        """Fill "Granica obszaru" by itself when the lines file has a layer ``region``.

        The layer is added to the project (once; logged) when it is not there yet. A region chosen
        by hand is kept.
        """
        if self.cb_region.currentLayer() is not None:
            return
        region = runner.region_layer_of(layer)
        if region is None:
            return
        source = region.source()
        for existing in QgsProject.instance().mapLayers().values():
            if existing.source() == source:
                self.cb_region.setLayer(existing)
                return
        region.setName(f"region ({layer.name()})")
        styles.style_region(region)
        QgsProject.instance().addMapLayer(region)
        self.cb_region.setLayer(region)
        self._say(ui_text.MSG_REGION_LOADED.format(name=region.name(), path=source.split("|")[0]))

    def _say(self, text: str) -> None:
        """Write one line to the panel log and to the QGIS message log."""
        self.log.append(text)
        logger.info(text)
        QApplication.processEvents()

    def _project_crs(self):
        """Return the project CRS, or None when it is geographic (degrees): lengths need metres."""
        crs = QgsProject.instance().crs()
        return None if (not crs.isValid() or crs.isGeographic()) else crs

    def _hide_other_groups(self) -> None:
        """One map, one theme: switch off the network group and earlier failure groups."""
        for group in QgsProject.instance().layerTreeRoot().children():
            if group.name().startswith("NetCascade – sieć") or group.name().startswith(
                "NetCascade – awaria"
            ):
                group.setItemVisibilityChecked(False)

    def _add_group(
        self,
        title: str,
        layers: dict[str, QgsVectorLayer],
        order: tuple[str, ...],
        hidden: tuple[str, ...] = (),
    ) -> None:
        group = QgsProject.instance().layerTreeRoot().insertGroup(0, title)
        for key in order:
            if key in layers:
                QgsProject.instance().addMapLayer(layers[key], False)
                node = group.addLayer(layers[key])
                if key in hidden:
                    node.setItemVisibilityChecked(False)

    def _net_layers(self) -> dict[str, QgsVectorLayer]:
        """Network layers that still exist in the project (the user may have removed them)."""
        out = {}
        for key, lid in self.net_layer_ids.items():
            layer = QgsProject.instance().mapLayer(lid)
            if layer is not None:
                out[key] = layer
        return out

    # ------------------------------------------------------------------ step 1

    def _build(self) -> None:
        """Button "Zbuduj sieć": read the layers, build the graph, log the report, draw the layers."""
        lines, stations = self.cb_lines.currentLayer(), self.cb_stations.currentLayer()
        crs = self._project_crs()
        if lines is None or stations is None:
            QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_NO_LAYERS)
            return
        if crs is None:
            QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_GEOGRAPHIC_CRS)
            return
        self.log.clear()
        try:
            region = self.cb_region.currentLayer()
            self.region_name = region.name() if region is not None else None
            self.params = BuildParams(
                snap_tolerance_m=self.sp_snap.value(),
                gap_tolerance_m=self.sp_gap.value(),
                boundary_margin_pct=self.sp_margin.value() / 100.0,
                boundary=runner.read_area(region, crs) if region is not None else None,
                boundary_as_source=self.chk_boundary.isChecked(),
                source_buffer_m=self._buffer(),
                junction_merge_m=self._merge(),
            )
            self._say(f"Czytam {lines.name()} i {stations.name()} w {crs.authid()}…")
            line_recs = runner.read_lines(lines, crs)
            station_recs = runner.read_stations(stations, self.cb_role.currentField() or None, crs)
            areas = self.cb_areas.currentLayer()
            with_outline = runner.attach_outlines(station_recs, areas, crs) if areas else []
            self.graph, self.report = runner.build(line_recs, station_recs, self.params)
            self._say_source_buffer(station_recs, with_outline, areas)
            self.osm_check_mw = None
            self.script_plant_mw = runner.script_min_plant_mw(stations)
            if self._profile().key == "power":
                self._say_plant_threshold()
            r = self.report
            self._say(
                f"Linie: {num(r.n_lines_used)}/{num(r.n_lines)} weszły do grafu (pominięte = oba końce w tej samej stacji). "
                f"Końce przyciągnięte do stacji: {num(r.n_line_ends_snapped)}, załatane szczeliny: {num(r.n_gaps_patched)}, "
                f"końce dołączone do środka innej linii: {num(r.n_t_joins)}."
            )
            self._say(
                f"Linie wieloczęściowe: {num(r.n_multipart_lines)} (z każdej wzięta najdłuższa część; "
                f"pominięte części: {num(r.n_parts_skipped)}, {num(r.skipped_parts_length_km, 1)} km)."
            )
            self._say(
                ui_text.MSG_JUNCTION_MERGE_OFF
                if r.junction_merge_m is None
                else ui_text.MSG_JUNCTION_MERGE.format(
                    x=runner_utils.fmt_g(r.junction_merge_m),
                    groups=num(r.n_merge_groups),
                    nodes=num(r.n_nodes_merged),
                    inside=num(r.n_connections_inside_merged),
                    km=num(r.merged_length_km, 1),
                )
            )
            self._say(
                f"Stacje dopasowane: {num(r.n_stations_matched)}/{num(r.n_stations)}"
                + (
                    f" (bez linii w tolerancji: {', '.join(r.unmatched_station_ids[:10])}{'…' if len(r.unmatched_station_ids) > 10 else ''})"
                    if r.unmatched_station_ids
                    else "."
                )
            )
            self._say_boundary_rule()
            self._say(ui_text.MSG_CHAIN_JUNCTIONS.format(n=num(r.n_junctions_contracted_simple)))
            self._say_stationless(
                r.n_stationless_components, r.n_stationless_nodes, r.stationless_length_km
            )
            self._say(
                f"Węzły grafu: {num(r.n_station_nodes)} stacji (w tym {num(r.n_unnamed_stations)} bez nazwy), {num(r.n_boundary_nodes)} granicznych, "
                f"{num(r.n_junction_nodes)} rozgałęzień (scalono {num(r.n_junctions_contracted)} węzłów technicznych). "
                f"Połączenia: {num(r.n_edges)}, długość {num(r.total_length_km, 1)} km, składowe spójne: {num(r.n_components)}, źródła: {num(r.n_sources)}."
            )
            if r.n_unnamed_stations:
                self._say(
                    f"Uwaga: {num(r.n_unnamed_stations)} linii kończy się w środku obszaru bez punktu w warstwie stacji "
                    "(puste niebieskie kółka). Traktuję je jak stacje bez nazwy, które nic nie zasilają. "
                    "Kliknij „Sprawdź końce linii w OSM”, żeby zobaczyć, co tam jest naprawdę."
                )
            if r.n_sources == 0:
                self._say(ui_text.MSG_NO_SOURCES)
            self.plant_areas_name = areas.name() if areas else None
            self._replace_net_layers(crs)
            self.station_layer_name = stations.name()
            self.btn_sim.setEnabled(True)
            self.btn_rand.setEnabled(True)
            self.random_pick = None
            self.btn_check.setEnabled(self._profile().supports_osm_check)
            self.iface.messageBar().pushSuccess(
                ui_text.PLUGIN_NAME, "Sieć zbudowana. Zaznacz stację i kliknij „Symuluj awarię”."
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Budowa sieci nie powiodła się")
            QMessageBox.critical(
                self, ui_text.PLUGIN_NAME, f"Budowa sieci nie powiodła się:\n{exc}"
            )

    def _say_boundary_rule(self) -> None:
        """Log which rule made the boundary nodes: the area polygon or the fallback strip."""
        r = self.report
        if r.boundary_rule == "area":
            self._say(
                ui_text.MSG_BOUNDARY_AREA.format(
                    layer=self.region_name,
                    tol=runner_utils.fmt_g(r.boundary_tolerance_m),
                    n=num(r.n_boundary_nodes),
                    ends=num(r.n_ends_on_boundary),
                )
            )
        else:
            self._say(
                ui_text.MSG_BOUNDARY_MARGIN.format(
                    pct=runner_utils.fmt_g(100 * r.boundary_margin_pct), n=num(r.n_boundary_nodes)
                )
            )

    def _say_stationless(self, n: int, nodes: int, km: float) -> None:
        """Log step 9 of the builder: components without any station dropped."""
        self._say(
            ui_text.MSG_STATIONLESS.format(n=num(n), nodes=num(nodes), km=num(km, 1))
            if n
            else ui_text.MSG_STATIONLESS_NONE
        )

    def _replace_net_layers(self, crs) -> None:
        """Recompute the reference betweenness / closeness and redraw the group *NetCascade – sieć*.

        Called after building, after the OSM check (the graph changed) and by "Wylosuj" when
        the network layers were deleted. Old network layers are removed first.
        """
        root = QgsProject.instance().layerTreeRoot()
        for layer in self._net_layers().values():
            node = root.findLayer(layer.id())
            group = node.parent() if node is not None else None
            QgsProject.instance().removeMapLayer(layer.id())
            if group is not None and group is not root and not group.children():
                group.parent().removeChildNode(group)
        self._say(ui_text.MSG_BC_REFERENCE)
        cent = runner.annotate_centrality(self.graph)
        if cent.approximate:
            self._say(ui_text.MSG_BC_APPROX.format(limit=EXACT_LIMIT, k=SAMPLE_K))
        net_layers = runner.network_layers(self.graph, crs)
        self._add_group(
            "NetCascade – sieć",
            net_layers,
            ("net_nodes", "net_edges"),
        )
        self.net_layer_ids = {k: v.id() for k, v in net_layers.items()}

    # ------------------------------------------------------------------ synthetic data

    def _synthetic(self) -> None:
        """Button "Wygeneruj dane syntetyczne": add the fictional layers and select them as input."""
        crs = self._project_crs()
        if crs is None:
            QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_GEOGRAPHIC_CRS)
            return
        try:
            params = SyntheticParams(seed=self.sp_seed.value())
            layers = runner.synthetic_layers(params, crs)
            self._add_group(
                f"NetCascade – dane syntetyczne (seed {params.seed})",
                layers,
                ("syn_stations", "syn_lines"),
            )
            self.cb_lines.setLayer(layers["syn_lines"])
            self.cb_stations.setLayer(layers["syn_stations"])
            self.cb_role.setField("role")
            self._say(
                f"Dane syntetyczne (seed {params.seed}): {layers['syn_stations'].featureCount()} stacji, "
                f"{layers['syn_lines'].featureCount()} linii. Kliknij „Zbuduj sieć”."
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Generowanie danych syntetycznych nie powiodło się")
            QMessageBox.critical(self, ui_text.PLUGIN_NAME, f"Generowanie nie powiodło się:\n{exc}")

    # ------------------------------------------------------------------ step 1b: OSM check

    def _say_source_buffer(self, stations, with_outline: list[str], areas) -> None:
        """Log step 0 of the builder: buffer radius, outlines found, objects absorbed per plant."""
        r = self.report
        if r.source_buffer_m is None:
            self._say(ui_text.MSG_SOURCE_BUFFER_OFF)
            return
        sources = [s for s in stations if s.is_source]
        self._say(
            ui_text.MSG_SOURCE_BUFFER.format(
                x=runner_utils.fmt_g(r.source_buffer_m),
                n_out=num(sum(1 for s in sources if s.id in set(with_outline))),
                n_src=num(len(sources)),
                layer=f" (warstwa {areas.name()})" if areas else " (brak warstwy obrysów)",
                ends=num(r.n_ends_in_source_area),
                n_abs=num(len(r.absorbed)),
            )
        )
        if r.sources_without_outline:
            name = {s.id: s.name or s.id for s in stations}
            self._say(
                ui_text.MSG_SOURCE_BUFFER_POINT.format(
                    names=", ".join(name[i] for i in r.sources_without_outline)
                )
            )
        for src in sorted({a["source_id"] for a in r.absorbed}):
            items = [a for a in r.absorbed if a["source_id"] == src]
            self._say(
                ui_text.MSG_SOURCE_ABSORBED.format(
                    source=items[0]["source_name"] or src,
                    items=", ".join(_absorbed_label(a) for a in items),
                )
            )

    def _say_plant_threshold(self) -> None:
        """Log the plant threshold of the panel and the one the stations layer was made with."""
        panel = styles.fmt(self.sp_plant_mw.value(), 1)
        script = self.script_plant_mw
        self._say(
            ui_text.MSG_MIN_PLANT_MW.format(
                panel=panel,
                layer=ui_text.MSG_MIN_PLANT_MW_UNKNOWN
                if script is None
                else ui_text.MSG_MIN_PLANT_MW_SCRIPT.format(mw=styles.fmt(script, 1)),
            )
        )
        if script is not None and abs(script - self.sp_plant_mw.value()) > 1e-9:
            self._say(
                ui_text.MSG_MIN_PLANT_MW_DIFFERENT.format(
                    panel=panel, mw=styles.fmt(script, 1), cli=f"{self.sp_plant_mw.value():g}"
                )
            )

    def _plant_meta(self) -> dict:
        """Plant threshold for ``run_metadata.json``: panel, last OSM check, download script."""
        return {
            "panel": self.sp_plant_mw.value(),
            "osm_check": self.osm_check_mw,
            "station_layer_script": self.script_plant_mw,
            "note": "osm_check = value used by the last OSM check (null = no check); "
            "station_layer_script = --min-plant-mw of fetch_osm_power.py (null = unknown)",
        }

    def _check_osm(self) -> None:
        """Button "Sprawdź końce linii w OSM": answers from the cache or Overpass, then the verdicts.

        The questions run in a background task (``runner.OsmCheckTask``): QGIS does not
        freeze, the progress bar moves, "Przerwij" ends it at once (:meth:`_cancel_osm`), and the buttons of the panel are
        locked meanwhile. Answers already known are read from ``<data file>_osm_check_cache.json``
        unless "Odśwież z OSM" is checked. The graph is changed only in :meth:`_osm_done`.
        """
        if self.graph is None:
            QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_BUILD_FIRST)
            return
        if self.osm_task is not None:
            return  # one check at a time
        crs = self._project_crs()
        prof = self._profile()
        ends = osm_check.dead_ends(self.graph)
        if not ends:
            self._say(ui_text.MSG_NO_DEAD_ENDS)
            return
        mw = self.sp_plant_mw.value()
        cache = OsmCache(runner.osm_cache_path(self.cb_lines.currentLayer()))
        refresh = self.chk_refresh.isChecked()
        area = self.params.boundary if self.params is not None else None
        self._say(
            f"Pytam OpenStreetMap o {num(len(ends))} końców linii "
            f"(stacje w promieniu {num(prof.check_radius_m)} m, linie {num(prof.line_radius_m)} m)…"
        )
        if prof.key == "power":
            self._say(ui_text.MSG_OSM_MIN_PLANT_MW.format(mw=styles.fmt(mw, 1)))
        self._say(ui_text.MSG_OSM_LEAVES_AREA if area else ui_text.MSG_OSM_LEAVES_EXTENT)
        if cache.path is not None:
            self._say(
                (ui_text.MSG_OSM_CACHE_REFRESH if refresh else ui_text.MSG_OSM_CACHE_FILE).format(
                    path=cache.path, n=num(len(cache.entries))
                )
            )
        graph = self.graph

        def work(progress, cancelled):
            return runner.check_dead_ends_osm(
                graph,
                crs,
                prof,
                min_plant_mw=mw,
                area_rings=area,
                cache=cache,
                refresh=refresh,
                progress=progress,
                cancelled=cancelled,
            )

        context = {"crs": crs, "prof": prof, "mw": mw, "cache": cache}
        if not self.background:
            try:
                summary, error = work(None, None), None
            except Exception as exc:  # noqa: BLE001
                summary, error = None, exc
            self._osm_done(summary, error, context)
            return
        self._set_busy(True)
        task = runner.OsmCheckTask(
            ui_text.TASK_OSM_CHECK,
            work,
            lambda summary, error: self._osm_done(summary, error, context),
            cache=cache,
        )
        task.progressChanged.connect(self._osm_progress)
        self.osm_task = task
        QgsApplication.taskManager().addTask(task)

    @pyqtSlot(float)
    def _osm_progress(self, share: float) -> None:
        """Move the progress bar of the OSM check (signal of the background task).

        Only the running check moves it: a signal of a check given up with "Przerwij" is ignored.
        """
        if self.osm_task is not None and self.sender() is self.osm_task:
            self.osm_bar.setValue(int(share))

    def _cancel_osm(self) -> None:
        """Button "Przerwij": end the OSM check at once.

        The panel is unlocked and the network stays as it was. The Overpass query already sent
        is given up in the background (``OsmCheckTask.abandon``): its answer, when it comes,
        changes nothing – not the network, not the cache file, not the log. A new check can be
        started right away; the abandoned one cannot touch its results.
        """
        task, self.osm_task = self.osm_task, None
        if task is None:
            return
        task.abandon()
        self._set_busy(False)
        self._say(ui_text.MSG_OSM_CANCELLED)

    def _set_busy(self, busy: bool) -> None:
        """Lock the panel while the OSM check runs in the background; show its progress row."""
        has_graph = self.graph is not None and not busy
        self.btn_build.setEnabled(not busy)
        self.btn_synth.setEnabled(not busy)
        self.btn_sim.setEnabled(has_graph)
        self.btn_rand.setEnabled(has_graph)
        self.btn_check.setEnabled(has_graph and self._profile().supports_osm_check)
        self.osm_row.setVisible(busy)
        self.osm_bar.setValue(0)

    def _osm_done(self, summary, error, context: dict) -> None:
        """Finish the OSM check in the main thread: apply the verdicts, log them, redraw."""
        self.osm_task = None
        self._set_busy(False)
        if error is not None:
            logger.error("Kontrola OSM nie powiodła się: %s", error)
            self._say(f"Kontrola OSM nie powiodła się: {error}")
            QMessageBox.critical(
                self, ui_text.PLUGIN_NAME, f"Kontrola OSM nie powiodła się:\n{error}"
            )
            return
        crs, prof, mw = context["crs"], context["prof"], context["mw"]
        try:
            if summary.cancelled:  # cancelled from the QGIS task bar, not with "Przerwij"
                self._say(ui_text.MSG_OSM_CANCELLED)
                return
            self._say_osm_sources(summary, context["cache"])
            if summary.error and summary.n_queried == 0 and summary.n_from_cache == 0:
                self._say(ui_text.MSG_OSM_FAILED + f" ({summary.error})")
                QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_OSM_FAILED)
                return
            changed = osm_check.apply_checks(self.graph, summary, self.chk_boundary.isChecked())
            self.osm_check_mw = mw if prof.key == "power" else None
            counts = {v: summary.count(v) for v in ui_text.CHECK_LABELS}
            self._say(
                "Wnioski z OSM: "
                + "; ".join(
                    f"{num(counts[v])} × {ui_text.CHECK_LABELS[v]}" for v in counts if counts[v]
                )
                + f". Zmieniono {num(changed)} węzłów."
            )
            for c in summary.checks:
                if c.verdict == osm_check.VERDICT_STATION:
                    self._say(
                        f"  {c.node_id}: stacja „{c.osm_name}” ({c.osm_type}, {num(c.osm_dist_m)} m)"
                    )
                    if c.osm_is_plant:
                        # one threshold for the OSM check and the download script
                        limit = styles.fmt(summary.min_plant_mw, 1)
                        self._say(
                            ui_text.MSG_PLANT_NO_OUTPUT.format(limit=limit)
                            if c.osm_plant_mw is None
                            else ui_text.MSG_PLANT_OUTPUT.format(
                                mw=styles.fmt(c.osm_plant_mw, 1),
                                limit=limit,
                                verdict=ui_text.PLANT_VERDICTS[c.osm_is_source],
                            )
                        )
                elif c.verdict == osm_check.VERDICT_NEAR_STATION:
                    self._say(
                        f"  {c.node_id}: koniec linii {num(c.near_station_dist_m)} m od stacji "
                        f"„{c.near_station_name}” – dołączony do niej"
                    )
            quiet = [
                c.node_id
                for c in summary.checks
                if c.on_area_boundary and not c.line_leaves_extent and not c.error
            ]
            if quiet:
                self._say(
                    ui_text.MSG_OSM_BOUNDARY_NOT_LEAVING.format(
                        n=num(len(quiet)), ids=", ".join(quiet)
                    )
                )
            self._say(
                ui_text.MSG_STATION_LOOPS.format(
                    n=num(summary.n_station_loops),
                    lines=num(summary.n_station_loop_lines),
                    km=num(summary.station_loops_km, 1),
                )
                if summary.n_station_loops
                else ui_text.MSG_STATION_LOOPS_NONE
            )
            self._say(ui_text.MSG_CHAIN_JUNCTIONS.format(n=num(summary.n_junctions_contracted)))
            self._say_stationless(
                summary.n_stationless_components,
                summary.n_stationless_nodes,
                summary.stationless_length_km,
            )
            r = self.report
            r.n_junctions_contracted_after_osm += summary.n_junctions_contracted
            r.n_station_loops_after_osm += summary.n_station_loops
            r.station_loops_km_after_osm += summary.station_loops_km
            nodes = list(self.graph.nodes(data=True))
            r.n_station_nodes = sum(1 for _, d in nodes if d["kind"] == "station")
            r.n_boundary_nodes = sum(1 for _, d in nodes if d["kind"] == "boundary")
            r.n_junction_nodes = sum(1 for _, d in nodes if d["kind"] == "junction")
            r.n_unnamed_stations = sum(
                1 for _, d in nodes if d["kind"] == "station" and d.get("origin") == "line_end"
            )
            r.n_edges = self.graph.number_of_edges()
            r.n_sources = sum(1 for _, d in nodes if d["role"] == "source")
            self._say(
                f"Sieć po kontroli: {num(r.n_station_nodes)} stacji (w tym {num(r.n_unnamed_stations)} bez nazwy), "
                f"{num(r.n_boundary_nodes)} granicznych, {num(r.n_junction_nodes)} rozgałęzień, "
                f"połączenia: {num(r.n_edges)}, źródła: {num(r.n_sources)}."
            )
            self._replace_net_layers(crs)
            self.iface.messageBar().pushSuccess(
                ui_text.PLUGIN_NAME, f"Kontrola OSM zakończona: zmieniono {num(changed)} węzłów."
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Kontrola OSM nie powiodła się")
            QMessageBox.critical(
                self, ui_text.PLUGIN_NAME, f"Kontrola OSM nie powiodła się:\n{exc}"
            )

    def _say_osm_sources(self, summary, cache) -> None:
        """Log where the answers came from: the cache (with their dates) and/or Overpass live."""
        if summary.n_from_cache:
            dates = ", ".join(_pl_date(d) for d in sorted(summary.cache_dates))
            self._say(
                ui_text.MSG_OSM_FROM_CACHE.format(
                    dates=dates, n=num(summary.n_from_cache), path=cache.path or "pamięć"
                )
            )
        if summary.n_queried:
            servers = "; ".join(
                f"{srv}" + (f" (dane OSM z {_pl_date(base[:10])})" if base else "")
                for srv, base in sorted(summary.servers)
            )
            self._say(ui_text.MSG_OSM_LIVE.format(n=num(summary.n_queried), servers=servers))
            for srv, base in sorted(summary.servers):
                days = _days_old(base)
                if days is not None and days > ui_text.OSM_STALE_DAYS:
                    self._say(
                        ui_text.MSG_OSM_STALE.format(
                            server=srv, date=_pl_date(base[:10]), days=days
                        )
                    )

    # ------------------------------------------------------------------ step 2

    def _selected_node_ids(self) -> list[str]:
        """Node ids selected on the map: in *Sieć – węzły*, else in the input stations layer.

        For the input layer the id is taken from ``node_id`` / ``station_id`` / ``id`` (the
        same fields the builder used), so a selected input station maps to its graph node.
        Ids not in the graph (e.g. a station with no line nearby) are dropped.
        """
        ids: list[str] = []
        net = self._net_layers().get("net_nodes")
        if net is not None:
            ids += [str(f["node_id"]) for f in net.selectedFeatures()]
        st = self.cb_stations.currentLayer()
        if not ids and st is not None:
            fields = {f.name() for f in st.fields()}
            for f in st.selectedFeatures():
                for c in ("node_id", "station_id", "id"):
                    if c in fields and f[c] not in (None, ""):
                        ids.append(str(f[c]))
                        break
                else:
                    ids.append(str(f.id()))
        return [i for i in ids if self.graph is not None and i in self.graph]

    def _random_pick(self) -> None:
        """Draw n random stations and select them in „Sieć – węzły” (the user can still edit the selection)."""
        if self.graph is None:
            QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_BUILD_FIRST)
            return
        n, seed = self.sp_rand_n.value(), self.sp_rand_seed.value()
        ids, pool = cascade.random_stations(self.graph, n, seed)
        if not ids:
            QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_RANDOM_EMPTY)
            return
        net = self._net_layers().get("net_nodes")
        if net is None:
            crs = self._project_crs()
            if crs is None:
                QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_GEOGRAPHIC_CRS)
                return
            self._replace_net_layers(crs)
            net = self._net_layers()["net_nodes"]
        st = self.cb_stations.currentLayer()
        if st is not None:
            st.removeSelection()
        wanted = set(ids)
        net.selectByIds([f.id() for f in net.getFeatures() if str(f["node_id"]) in wanted])
        # show the network so the drawn stations are visible (one map, one theme)
        self._hide_other_groups()
        node = QgsProject.instance().layerTreeRoot().findLayer(net.id())
        if node is not None:
            node.setItemVisibilityChecked(True)
            if node.parent() is not None:
                node.parent().setItemVisibilityChecked(True)
        self.random_pick = {"n": n, "seed": seed, "pool": pool, "node_ids": ids}
        if n > pool:
            self._say(ui_text.MSG_RANDOM_CAPPED.format(n=n, pool=pool))
        self._say(
            f"Wylosowano {len(ids)} z {pool} stacji (seed {seed}): "
            + ", ".join(self.graph.nodes[i].get("name") or i for i in ids[:25])
            + (" …" if len(ids) > 25 else "")
            + ". Są zaznaczone w warstwie „Sieć – węzły” – kliknij „Symuluj awarię”."
        )

    def _selection_meta(self, initial: list[str]) -> dict:
        """Describe how the failed stations were chosen, for run_metadata.json.

        ``random`` only if the simulated stations are exactly the last draw; any manual change
        of the selection makes it ``manual``.
        """
        rp = self.random_pick
        if rp is not None and sorted(initial) == rp["node_ids"]:
            return {
                "mode": "random",
                "n": rp["n"],
                "seed": rp["seed"],
                "pool": rp["pool"],
                "pool_rule": "stacje z połączeniem ze źródłem przed awarią",
            }
        return {"mode": "manual"}

    def _confirm_slow_run(self) -> bool:
        """Ask before a capacity run that would freeze QGIS for long.

        Estimate from ``cascade.wave_seconds``; below ``ui_text.SLOW_WAVE_S`` per wave no question.
        The estimate, and a refusal, go to the panel log: nothing is skipped silently.
        """
        try:
            origins, wave = cascade.wave_seconds(self.graph, self._profile().flow)
        except ValueError:
            return True  # the run itself reports the missing stations / sources
        if wave < ui_text.SLOW_WAVE_S:
            return True
        waves = self.sp_max_waves.value()
        text = ui_text.MSG_SLOW_CAPACITY.format(
            origins=origins,
            nodes=self.graph.number_of_nodes(),
            wave=_duration(wave),
            waves=waves,
            total=_duration(wave * (waves + 1)),
        )
        self._say(f"Uwaga: {origins} stacji w przepływie, szacunkowo {_duration(wave)} na falę.")
        answer = QMessageBox.question(
            self, ui_text.PLUGIN_NAME, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if answer != QMessageBox.Yes:
            self._say("Symulacja pojemnościowa przerwana przez użytkownika przed startem.")
            return False
        return True

    def _simulate(self) -> None:
        """Button "Symuluj awarię": run the model on the selected stations and show every result.

        Order: simulation → log (cut stations, waves) → betweenness after the failure → failure
        layers (other groups hidden: one map, one theme) → output folder → chart window.
        """
        if self.graph is None:
            QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_BUILD_FIRST)
            return
        initial = self._selected_node_ids()
        if not initial:
            QMessageBox.warning(self, ui_text.PLUGIN_NAME, ui_text.MSG_NO_SELECTION)
            return
        mode = self._mode()
        if mode == cascade.MODE_CAPACITY and not self._confirm_slow_run():
            return
        crs = self._project_crs()
        try:
            names = ", ".join(self.graph.nodes[n].get("name") or n for n in initial)
            self._say(f"Awaria: {names} – model {ui_text.MODE_LABELS[mode]}")
            result = runner.simulate(
                self.graph,
                initial,
                self.chk_supply.isChecked(),
                mode=mode,
                alpha=self.sp_alpha.value(),
                overload=self.cb_overload.currentData(),
                flow=self._profile().flow,
                max_steps=self.sp_max_waves.value(),
            )
            m = result.final_metrics()
            cut = runner.cut_station_names(self.graph, result)
            counted = result.supply_status == cascade.SUPPLY_ACTIVE
            if not counted:
                # said before the result: "0 cut" would look like a resilient network
                self._say(
                    ui_text.MSG_SUPPLY_OFF
                    if result.supply_status == cascade.SUPPLY_OFF
                    else ui_text.MSG_SUPPLY_NO_SOURCES
                )
            if runner.is_capacity(result):
                self._say_waves(result)
            if counted:
                self._say(
                    f"Skutek: {num(m['n_nodes_cut'])} węzłów odciętych od źródła (w tym stacji: {num(len(cut))}), "
                    f"składowych spójnych: {num(m['n_components'])}, największa składowa S = {num(m['S'], 3)}."
                )
            else:
                self._say(
                    f"Skutek: odcięcia od źródła nie są liczone ({ui_text.SUPPLY_NOTES[result.supply_status]}); "
                    f"składowych spójnych: {num(m['n_components'])}, największa składowa S = {num(m['S'], 3)}."
                )
            if cut:
                self._say(
                    "Odcięte stacje: " + ", ".join(cut[:25]) + (" …" if len(cut) > 25 else "")
                )
            self._say("Liczę betweenness po awarii…")
            after = runner.failure_centrality(self.graph, result)
            # stations only: junctions J… and boundary nodes B… stay in the layer fields
            gain = runner_utils.top_changes(self.graph, after, 5)
            if gain:
                self._say(
                    "Trasy przejmują (betweenness przed → po): "
                    + "; ".join(
                        f"{self.graph.nodes[n].get('name') or n} {num(b, 3)} → {num(a, 3)}"
                        for n, b, a in gain
                    )
                )
            layers = runner.state_layers(self.graph, result, crs, after)
            net_layers = self._net_layers()
            if len(net_layers) < 3:
                # the user removed the network group from the project: rebuild the layers for the GPKG
                net_layers = runner.network_layers(self.graph, crs)
            self._hide_other_groups()
            tag = (
                f" (pojemnościowy α={runner_utils.fmt_g(self.sp_alpha.value())})"
                if runner.is_capacity(result)
                else ""
            )
            self._add_group(
                f"NetCascade – awaria: {names[:40]}{tag}",
                layers,
                (
                    "state_nodes",
                    "state_bc",
                    "state_bc_before",
                    "state_cc",
                    "state_cc_before",
                    "state_edges",
                ),
                hidden=("state_bc_before", "state_cc", "state_cc_before"),
            )
            self.state_layer_ids = {k: v.id() for k, v in layers.items()}
            root = Path(QgsProject.instance().absolutePath() or Path.home()) / "NetCascade_wyniki"
            folder = runner.output_folder(root, initial)
            extra = {
                "line_layer": self.cb_lines.currentLayer().name(),
                "station_layer": self.station_layer_name,
                "role_field": self.cb_role.currentField(),
                "plant_areas_layer": self.plant_areas_name,
                "region_layer": self.region_name,
                "crs": crs.authid(),
                "qgis_project": QgsProject.instance().fileName(),
                "initial_selection": self._selection_meta(initial),
                "min_source_plant_mw": self._plant_meta(),
            }
            runner.save_outputs(
                folder,
                {**net_layers, **layers},
                self.graph,
                result,
                self.report,
                self.params,
                extra,
                after,
            )
            self.last_result, self.last_folder, self.last_after = result, folder, after
            cap = runner.is_capacity(result)
            self.sl_wave.blockSignals(True)
            self.sl_wave.setRange(0, result.n_steps if cap else 0)
            self.sl_wave.setValue(result.n_steps if cap else 0)
            self.sl_wave.blockSignals(False)
            self.lbl_wave.setText(f"{result.n_steps} / {result.n_steps}" if cap else "fala –")
            self.box_wave.setEnabled(cap and result.n_steps > 0)
            self.btn_chart.setEnabled(True)
            self.btn_folder.setEnabled(True)
            self._say(f"Zapisano: {folder}")
            self.iface.messageBar().pushSuccess(
                ui_text.PLUGIN_NAME,
                f"Awaria {names[:40]}: odcięte stacje: {num(len(cut))}."
                if counted
                else f"Awaria {names[:40]}: {ui_text.SUPPLY_NOTES[result.supply_status]}.",
            )
            self._show_chart()
        except Exception as exc:  # noqa: BLE001
            logger.exception("Symulacja nie powiodła się")
            QMessageBox.critical(self, ui_text.PLUGIN_NAME, f"Symulacja nie powiodła się:\n{exc}")

    def _say_waves(self, result) -> None:
        """Log the capacity cascade: settings, zero-load connections and one line per wave."""
        sc = result.scenario
        self._say(
            f"Przepływ: {ui_text.FLOW_LABELS[sc.flow]}; α = {runner_utils.fmt_g(sc.alpha)}; przeciążone połączenia: "
            f"{ui_text.OVERLOAD_LABELS[sc.overload]}."
        )
        # counted on the network before the failure, with the initial failure's own
        zero = cascade.zero_load_counts(result)
        if zero["zero_load"]:
            self._say(
                ui_text.MSG_ZERO_LOAD.format(
                    n=num(zero["zero_load"]),
                    total=num(zero["connections"]),
                    initial=num(zero["zero_load_initial"]),
                    off=num(zero["zero_load_off"]),
                )
            )
        for s in result.steps:
            m = s.metrics
            eff = m.get("flow_efficiency_rel")
            self._say(
                f"  fala {s.step}: wyłączone połączenia {num(len(s.failed_edges))}, przeciążone po fali "
                f"{num(len(s.overloaded_edges))}, max obciążenie/pojemność {num(m['max_load_ratio'], 2)}, "
                f"odcięte węzły {num(m['n_nodes_cut'])}"
                + (f", sprawność przepływu {num(eff, 3)}" if eff is not None else "")
            )
        self._say(
            f"Kaskada: {num(result.n_steps)} fal, stop – {ui_text.STOP_LABELS.get(result.stop_reason, result.stop_reason)}."
        )

    def _show_chart(self) -> None:
        """Open the chart window: summary, waves (capacity), betweenness/closeness before and after."""
        if self.last_result is None:
            return
        items = charts.chart_items(self.graph, self.last_result, self.last_after)
        dlg = ChartDialog(items, self, self.last_folder, self._say)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        self.chart_dialog = dlg
        dlg.show()

    def _open_folder(self) -> None:
        """Open the output folder of the last failure in the system file browser."""
        if self.last_folder:
            webbrowser.open(self.last_folder.as_uri())
