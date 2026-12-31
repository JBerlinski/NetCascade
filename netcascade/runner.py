"""Bridge between QGIS layers and the pure-Python core (no widgets here; the panel calls it).

The panel (``dock_widget.py``) decides *when* things happen; this module does the work
that needs QGIS: reading features, making memory layers, styling them, writing files.
Everything numeric is delegated to ``netcascade/core``. Sections, in the order of use:

* **reading** – ``read_lines`` / ``read_stations`` turn layer features into
  ``LineInput`` / ``StationInput`` in the project CRS (reprojected on the fly);
  ``pick_role_field`` chooses the field that marks power plants.
* **layers** – ``network_layers`` draws the built graph: *Sieć – węzły* (``net_nodes``) and
  *Sieć – połączenia* (``net_edges``).
* **centrality** – ``annotate_centrality`` (intact network: ``bc``, ``closeness`` – the
  reference values for the before/after comparison), ``failure_centrality`` (after the failure),
  ``measure_layers`` (blue class layers: supplied stations after the failure and every station
  before it, one legend).
* **synthetic data / OSM check** – thin wrappers that add QGIS layers or coordinate
  transforms around ``core.synthetic`` and ``core.osm_check``.
* **simulation** – ``simulate`` (Scenario from the panel settings → ``cascade.run_cascade``),
  ``state_layers`` (*Awaria – stan węzłów / połączeń* + measure layers), ``show_wave``
  (the slider "Pokaż stan po fali" rewrites the state fields).
* **output** – ``output_folder`` and ``save_outputs``: everything a failure produces is
  written to ``<project folder>/NetCascade_wyniki/<YYYYmmdd_HHMM>_awaria_<ids>/``:
  ``results.gpkg`` (all network and failure layers), ``node_states.csv``,
  ``waves.csv`` + ``edge_states.csv`` (capacity model), ``run_metadata.json`` (every setting,
  build report, scenario, final metrics, input hash) and ``figures/*.png|svg``.

Layers are QGIS *memory* layers: they live in the project until QGIS closes; the GPKG in
the output folder is the permanent copy. Layer names, abstracts and legends: ``ui_text``.
"""

from __future__ import annotations

import csv
import json
import logging
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import networkx as nx
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsTask,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QVariant

from netcascade import charts, styles, ui_text
from netcascade.core import cascade, osm_check, synthetic
from netcascade.core.builder import (
    ORIGIN_LINE_END,
    BuildParams,
    BuildReport,
    LineInput,
    StationInput,
    build_network,
)
from netcascade.core.cascade import node_state_code
from netcascade.core.centrality import Centrality, compute_centrality
from netcascade.core.osm_cache import OsmCache
from netcascade.core.profiles import MIN_SOURCE_PLANT_MW, NetworkProfile

logger = logging.getLogger("NetCascade")


# --------------------------------------------------------------------------- reading


def _transformer(
    layer: QgsVectorLayer, target: QgsCoordinateReferenceSystem
) -> QgsCoordinateTransform | None:
    """Return a transform from the layer CRS to ``target`` (None when they are the same)."""
    return (
        None
        if layer.crs() == target
        else QgsCoordinateTransform(layer.crs(), target, QgsProject.instance())
    )


def _is_source(value: Any) -> bool:
    """Tell whether a role-field value marks a source (``plant``, ``source``, ``elektrownia``…)."""
    return value is not None and str(value).strip().lower() in ui_text.SOURCE_VALUES


def _feature_id(f: QgsFeature, fields: set[str], candidates: tuple[str, ...]) -> str:
    """Return the first non-empty id field from ``candidates``, else the QGIS feature id."""
    for c in candidates:
        if c in fields and f[c] not in (None, ""):
            return str(f[c])
    return str(f.id())


def read_lines(layer: QgsVectorLayer, target_crs: QgsCoordinateReferenceSystem) -> list[LineInput]:
    """Convert a line layer to :class:`LineInput` records (longest part of multi-part lines).

    The other parts of a multi-part feature are not used; their number and length are kept on
    the record (``n_skipped_parts``, ``skipped_length_m``) and summed in the build report and
    the log.
    """
    fields = {f.name() for f in layer.fields()}
    tr = _transformer(layer, target_crs)
    out: list[LineInput] = []
    for f in layer.getFeatures():
        geom = QgsGeometry(f.geometry())
        if geom.isEmpty():
            continue
        if tr:
            geom.transform(tr)
        parts = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
        parts = [p for p in parts if len(p) >= 2]
        if not parts:
            continue
        lengths = [QgsGeometry.fromPolylineXY(p).length() for p in parts]
        longest = max(range(len(parts)), key=lengths.__getitem__)
        attrs = {name: f[name] for name in fields}
        out.append(
            LineInput(
                _feature_id(f, fields, ("edge_id", "line_id", "osm_id", "id")),
                [(pt.x(), pt.y()) for pt in parts[longest]],
                attrs,
                n_skipped_parts=len(parts) - 1,
                skipped_length_m=sum(lengths) - lengths[longest],
            )
        )
    return out


ROLE_FIELD_CANDIDATES = ("role", "rola", "power", "join_power", "typ", "type")


def pick_role_field(layer: QgsVectorLayer) -> str | None:
    """Pick the role field: the first candidate that actually marks at least one source.

    A field called ``role`` that says ``transit`` everywhere (files where plants are marked in
    another field) must not win over ``join_power`` that holds ``plant``. Falls back to the
    first existing candidate.
    """
    names = [n for n in ROLE_FIELD_CANDIDATES if layer.fields().indexOf(n) >= 0]
    for n in names:
        values = layer.uniqueValues(layer.fields().indexOf(n), 1000)
        if any(_is_source(v) for v in values):
            return n
    return names[0] if names else None


def read_stations(
    layer: QgsVectorLayer, role_field: str | None, target_crs: QgsCoordinateReferenceSystem
) -> list[StationInput]:
    """Convert a point (or polygon → centroid) layer to :class:`StationInput` records."""
    fields = {f.name() for f in layer.fields()}
    tr = _transformer(layer, target_crs)
    out: list[StationInput] = []
    for f in layer.getFeatures():
        geom = QgsGeometry(f.geometry())
        if geom.isEmpty():
            continue
        if tr:
            geom.transform(tr)
        pt = (
            geom.asPoint()
            if QgsWkbTypes.flatType(geom.wkbType()) == QgsWkbTypes.Point
            else geom.centroid().asPoint()
        )
        name = ""
        for c in ("name", "nazwa", "join_name"):
            if c in fields and f[c] not in (None, ""):
                name = str(f[c])
                break
        out.append(
            StationInput(
                _feature_id(f, fields, ("node_id", "station_id", "id")),
                pt.x(),
                pt.y(),
                name,
                bool(role_field and role_field in fields and _is_source(f[role_field])),
                {k: f[k] for k in fields},
            )
        )
    return out


def script_min_plant_mw(layer: QgsVectorLayer | None) -> float | None:
    """Plant threshold [MW] the download script used for the role field of ``layer``.

    ``scripts/fetch_osm_power.py`` writes ``min_plant_mw`` into the table ``metadata`` of its
    GeoPackage. ``None`` when the layer is not from such a file (other data, synthetic layers).
    The panel compares it with its own field, so a different threshold is never silent.
    """
    if layer is None:
        return None
    path = layer.source().split("|")[0]
    if not path.lower().endswith(".gpkg") or not Path(path).is_file():
        return None
    meta = QgsVectorLayer(f"{path}|layername=metadata", "metadata", "ogr")
    if not meta.isValid() or not {"key", "value"} <= set(meta.fields().names()):
        return None
    for f in meta.getFeatures():
        if f["key"] == "min_plant_mw":
            try:
                return float(f["value"])
            except (TypeError, ValueError):
                return None
    return None


def attach_outlines(
    stations: list[StationInput], layer: QgsVectorLayer, target_crs: QgsCoordinateReferenceSystem
) -> list[str]:
    """Give the stations the outline of the polygon with the same id (``plant_areas``).

    Ids are matched like in :func:`read_stations` (``node_id`` / ``station_id`` / ``id``).
    Every ring (exterior and holes of every polygon part) is kept, without the closing vertex.
    Returns the ids of the stations that got an outline.
    """
    fields = {f.name() for f in layer.fields()}
    tr = _transformer(layer, target_crs)
    rings: dict[str, list[list[tuple[float, float]]]] = {}
    for f in layer.getFeatures():
        geom = QgsGeometry(f.geometry())
        if geom.isEmpty():
            continue
        if tr:
            geom.transform(tr)
        polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
        rings[_feature_id(f, fields, ("node_id", "station_id", "id"))] = [
            [(p.x(), p.y()) for p in ring[:-1]] for poly in polys for ring in poly if len(ring) > 3
        ]
    got = []
    for s in stations:
        if rings.get(s.id):
            s.outline = rings[s.id]
            got.append(s.id)
    return got


def read_area(
    layer: QgsVectorLayer, target_crs: QgsCoordinateReferenceSystem
) -> list[list[tuple[float, float]]]:
    """Rings (outer and holes, without the closing vertex) of every polygon of ``layer``.

    The layer "Granica obszaru" (``region`` of ``fetch_osm_power.py``) in the project CRS; all
    features together make the study area (``BuildParams.boundary``).
    """
    tr = _transformer(layer, target_crs)
    rings: list[list[tuple[float, float]]] = []
    for f in layer.getFeatures():
        geom = QgsGeometry(f.geometry())
        if geom.isEmpty():
            continue
        if tr:
            geom.transform(tr)
        polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
        rings += [[(pt.x(), pt.y()) for pt in ring[:-1]] for poly in polys for ring in poly]
    return [r for r in rings if len(r) >= 3]


def region_layer_of(lines: QgsVectorLayer | None) -> QgsVectorLayer | None:
    """Return the layer ``region`` of the GeoPackage the lines come from, or None.

    ``scripts/fetch_osm_power.py`` writes the polygon the lines were clipped to as ``region``;
    the panel fills the field "Granica obszaru" with it.
    """
    if lines is None:
        return None
    path = lines.source().split("|")[0]
    if not path.lower().endswith(".gpkg") or not Path(path).is_file():
        return None
    layer = QgsVectorLayer(f"{path}|layername=region", "region", "ogr")
    if (
        not layer.isValid()
        or QgsWkbTypes.geometryType(layer.wkbType()) != QgsWkbTypes.PolygonGeometry
    ):
        return None
    return layer


def build(
    lines: list[LineInput], stations: list[StationInput], params: BuildParams
) -> tuple[nx.Graph, BuildReport]:
    """Build the network graph (thin wrapper, kept for symmetry with the dock)."""
    return build_network(lines, stations, params)


# --------------------------------------------------------------------------- layers


def _mem_layer(
    kind: str, name: str, crs: QgsCoordinateReferenceSystem, fields: list[tuple[str, Any]]
) -> QgsVectorLayer:
    """Create an empty memory layer (``Point`` / ``LineString`` / ``MultiLineString``) with fields."""
    layer = QgsVectorLayer(f"{kind}?crs={crs.authid()}", name, "memory")
    qf = QgsFields()
    for fname, ftype in fields:
        qf.append(QgsField(fname, ftype))
    layer.dataProvider().addAttributes(qf)
    layer.updateFields()
    return layer


def _add(layer: QgsVectorLayer, rows: list[tuple[QgsGeometry, list[Any]]]) -> None:
    """Add (geometry, attribute list) rows as features; row order = drawing order."""
    feats = []
    for geom, attrs in rows:
        f = QgsFeature(layer.fields())
        f.setGeometry(geom)
        f.setAttributes(attrs)
        feats.append(f)
    layer.dataProvider().addFeatures(feats)
    layer.updateExtents()


def _edge_geometry(d: dict[str, Any]) -> QgsGeometry:
    """Return the multi-line geometry of a connection: all its original line pieces (``parts``)."""
    return QgsGeometry.fromMultiPolylineXY(
        [[QgsPointXY(x, y) for x, y in part] for part in d["parts"]]
    )


def network_layers(graph: nx.Graph, crs: QgsCoordinateReferenceSystem) -> dict[str, QgsVectorLayer]:
    """Create the network layers of step 1 from the built graph.

    ``net_nodes`` (*Sieć – węzły*): one point per node with ``kind``, ``kind_label``,
    ``style`` (symbol key; unnamed stations get ``station_unnamed``), ``name``, ``role``,
    ``origin``, ``osm_check``, ``degree``, ``snap_dist_m``, ``absorbed`` (objects aggregated
    into a source plant), ``merged`` (nodes of one intersection merged into this node). No betweenness / closeness here:
    the values of the intact network are shown only next to the values after a failure
    (failure layers).
    ``net_edges`` (*Sieć – połączenia*): one multi-line per connection with ``line_ids``,
    ``n_lines`` and ``length_m`` (sum of parallel lines).
    """
    ln = _mem_layer(
        "Point",
        ui_text.LAYER_NAMES["net_nodes"],
        crs,
        [
            ("node_id", QVariant.String),
            ("kind", QVariant.String),
            ("kind_label", QVariant.String),
            ("style", QVariant.String),
            ("name", QVariant.String),
            ("role", QVariant.String),
            ("origin", QVariant.String),
            ("osm_check", QVariant.String),
            ("degree", QVariant.Int),
            ("snap_dist_m", QVariant.Double),
            ("absorbed", QVariant.String),
            ("merged", QVariant.String),
        ],
    )
    rows = []
    for n, d in graph.nodes(data=True):
        unnamed = d["kind"] == "station" and d.get("origin") == ORIGIN_LINE_END
        label = (
            ui_text.STATION_ORIGIN_LABELS.get(d.get("origin"), "stacja")
            if d["kind"] == "station"
            else ui_text.KIND_LABELS[d["kind"]]
        )
        rows.append(
            (
                QgsGeometry.fromPointXY(QgsPointXY(d["x"], d["y"])),
                [
                    n,
                    d["kind"],
                    label,
                    "station_unnamed" if unnamed else d["kind"],
                    d.get("name", ""),
                    d.get("role"),
                    d.get("origin", ""),
                    d.get("osm_check", ""),
                    graph.degree(n),
                    d.get("snap_dist_m"),
                    d.get("absorbed") or "",
                    d.get("merged") or "",
                ],
            )
        )
    _add(ln, rows)
    styles.apply_network_node_style(ln)
    ln.setAbstract(ui_text.LAYER_ABSTRACTS["net_nodes"])

    le = _mem_layer(
        "MultiLineString",
        ui_text.LAYER_NAMES["net_edges"],
        crs,
        [
            ("edge_id", QVariant.String),
            ("from_node", QVariant.String),
            ("to_node", QVariant.String),
            ("line_ids", QVariant.String),
            ("n_lines", QVariant.Int),
            ("length_m", QVariant.Double),
        ],
    )
    rows = []
    for u, v, d in graph.edges(data=True):
        rows.append(
            (
                _edge_geometry(d),
                [
                    f"{u}–{v}",
                    u,
                    v,
                    ",".join(d["line_ids"]),
                    len(d["line_ids"]),
                    round(d["length_m_sum"], 1),
                ],
            )
        )
    _add(le, rows)
    styles.apply_network_edge_style(le)
    le.setAbstract(ui_text.LAYER_ABSTRACTS["net_edges"])
    return {"net_nodes": ln, "net_edges": le}


# --------------------------------------------------------------------------- centrality


def annotate_centrality(graph: nx.Graph) -> Centrality:
    """Compute betweenness / closeness / degree on the intact graph and store them on the nodes.

    ``bc`` and ``closeness`` on the nodes are the reference values for the before/after
    comparison (``bc_before``, ``cc_before`` in the failure layers and ``node_states.csv``).
    """
    cent = compute_centrality(graph)
    for n, d in graph.nodes(data=True):
        d["bc"] = round(cent.betweenness.get(n, 0.0), 6)
        c = cent.closeness.get(n)
        d["closeness"] = None if c is None else round(c, 6)
    return cent


def failure_centrality(graph: nx.Graph, result: cascade.Result) -> Centrality:
    """Betweenness and closeness on the network without the failed nodes.

    Betweenness is normalised by the pair count of the intact component and closeness by the
    size of the intact network, so before/after are comparable and nodes in a small cut-off
    fragment do not look central.
    """
    failed = [n for n, st in result.node_state.items() if node_state_code(st) == "initial"]
    damaged = graph.copy()
    damaged.remove_edges_from(
        k for k, st in result.edge_state.items() if st.get("failed") and damaged.has_edge(*k)
    )
    damaged.remove_nodes_from(failed)
    size = {n: len(comp) for comp in nx.connected_components(graph) for n in comp}
    return compute_centrality(damaged, norm_size=size, reference_size=graph.number_of_nodes())


#: measure layers of one failure: layer key → (measure attribute on the intact graph, field of
#: the "after" layer); the "before" layer of the same measure is ``<key>_before``
MEASURES = {"state_bc": ("bc", "bc_after"), "state_cc": ("closeness", "cc_after")}


def measure_layers(
    graph: nx.Graph,
    result: cascade.Result,
    after: Centrality,
    crs: QgsCoordinateReferenceSystem,
    key: str,
) -> dict[str, QgsVectorLayer]:
    """Two maps of one measure with one legend: after the failure (``key``) and before (``key_before``).

    *After* (``state_bc`` / ``state_cc``): supplied stations after the failure, fields
    ``bc_before``, ``bc_after``, ``bc_delta`` (``cc_*``). *Before* (``state_bc_before`` /
    ``state_cc_before``): every station of the intact network, field ``bc_before``
    (``cc_before``). Both get the same 5 Jenks classes, computed on the values of both maps
    together (Brewer and Pickle 2002), so they can be compared side by side.
    """
    attr, field = MEASURES[key]
    f_before, f_delta = field.replace("after", "before"), field.replace("after", "delta")
    values = after.betweenness if key == "state_bc" else after.closeness
    # supplied stations only: switched-off and cut stations are shown by the state layer
    live = [
        (n, round(values[n], 6))
        for n, d in graph.nodes(data=True)
        if d["kind"] == "station"
        and values.get(n) is not None
        and node_state_code(result.node_state[n]) == "ok"
    ]
    intact = [
        (n, d[attr])
        for n, d in graph.nodes(data=True)
        if d["kind"] == "station" and d.get(attr) is not None
    ]
    limits = styles.jenks_limits([v for _, v in intact] + [v for _, v in live])

    layer = _mem_layer(
        "Point",
        ui_text.LAYER_NAMES[key],
        crs,
        [
            ("node_id", QVariant.String),
            ("name", QVariant.String),
            ("state", QVariant.String),
            (f_before, QVariant.Double),
            (field, QVariant.Double),
            (f_delta, QVariant.Double),
        ],
    )
    rows = []
    for n, v in sorted(live, key=lambda t: t[1]):
        d = graph.nodes[n]
        b = d.get(attr)
        rows.append(
            (
                QgsGeometry.fromPointXY(QgsPointXY(d["x"], d["y"])),
                [
                    n,
                    d.get("name", ""),
                    node_state_code(result.node_state[n]),
                    b,
                    v,
                    None if b is None else round(v - b, 6),
                ],
            )
        )
    _add(layer, rows)
    styles.apply_measure_style(layer, field, limits)
    layer.setAbstract(ui_text.LAYER_ABSTRACTS[key])

    before = _mem_layer(
        "Point",
        ui_text.LAYER_NAMES[f"{key}_before"],
        crs,
        [("node_id", QVariant.String), ("name", QVariant.String), (f_before, QVariant.Double)],
    )
    rows = []
    for n, v in sorted(intact, key=lambda t: t[1]):  # larger values drawn last (on top)
        d = graph.nodes[n]
        rows.append(
            (QgsGeometry.fromPointXY(QgsPointXY(d["x"], d["y"])), [n, d.get("name", ""), v])
        )
    _add(before, rows)
    styles.apply_measure_style(before, f_before, limits)
    before.setAbstract(ui_text.LAYER_ABSTRACTS[f"{key}_before"])
    return {key: layer, f"{key}_before": before}


# --------------------------------------------------------------------------- synthetic data


def synthetic_layers(
    params: synthetic.SyntheticParams, crs: QgsCoordinateReferenceSystem
) -> dict[str, QgsVectorLayer]:
    """Generate a fictional network and return ``syn_lines`` / ``syn_stations`` memory layers."""
    lines, stations = synthetic.generate(params)
    ls = _mem_layer(
        "Point",
        ui_text.LAYER_NAMES["syn_stations"].format(seed=params.seed),
        crs,
        [
            ("node_id", QVariant.String),
            ("name", QVariant.String),
            ("power", QVariant.String),
            ("role", QVariant.String),
        ],
    )
    _add(
        ls,
        [
            (
                QgsGeometry.fromPointXY(QgsPointXY(st.x, st.y)),
                [
                    st.id,
                    st.name,
                    st.attrs.get("power", ""),
                    "source" if st.is_source else "transit",
                ],
            )
            for st in stations
        ],
    )
    ll = _mem_layer(
        "LineString",
        ui_text.LAYER_NAMES["syn_lines"].format(seed=params.seed),
        crs,
        [("line_id", QVariant.String), ("voltage", QVariant.String), ("power", QVariant.String)],
    )
    _add(
        ll,
        [
            (
                QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in ln.coords]),
                [ln.id, ln.attrs.get("voltage", ""), ln.attrs.get("power", "")],
            )
            for ln in lines
        ],
    )
    for layer in (ls, ll):
        layer.setAbstract(ui_text.LAYER_ABSTRACTS["synthetic"])
    return {"syn_stations": ls, "syn_lines": ll}


# --------------------------------------------------------------------------- OSM check


def check_dead_ends_osm(
    graph: nx.Graph,
    crs: QgsCoordinateReferenceSystem,
    profile: NetworkProfile,
    radius_m: float | None = None,
    fetch: Callable[[str], list[dict[str, Any]]] | None = None,
    min_plant_mw: float = MIN_SOURCE_PLANT_MW,
    area_rings: list[list[tuple[float, float]]] | None = None,
    cache: OsmCache | None = None,
    refresh: bool = False,
    progress: Callable[[float], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> osm_check.CheckSummary:
    """Run the OSM dead-end check (coordinates converted to WGS84 here).

    ``min_plant_mw``: a plant found in OSM is a source from this output on (panel field).
    ``area_rings``: the study area in the project CRS (``BuildParams.boundary``); "an OSM line
    leaves the area" is then measured against it, else against the data rectangle.
    ``cache`` / ``refresh``: disk cache of the answers; ``progress`` / ``cancelled``: for
    :class:`OsmCheckTask`. Reads the graph only, so it can run in a background thread.
    """
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    tr = QgsCoordinateTransform(crs, wgs, QgsProject.instance())

    def to_latlon(x: float, y: float) -> tuple[float, float]:
        pt = tr.transform(QgsPointXY(x, y))
        return pt.y(), pt.x()

    xs = [d["x"] for _, d in graph.nodes(data=True)]
    ys = [d["y"] for _, d in graph.nodes(data=True)]
    corners = [to_latlon(x, y) for x in (min(xs), max(xs)) for y in (min(ys), max(ys))]
    extent = (
        min(c[0] for c in corners),
        min(c[1] for c in corners),
        max(c[0] for c in corners),
        max(c[1] for c in corners),
    )
    kwargs = {} if fetch is None else {"fetch": fetch}
    area = [[to_latlon(x, y) for x, y in ring] for ring in area_rings] if area_rings else None
    summary = osm_check.check_dead_ends(
        graph,
        to_latlon,
        extent,
        profile,
        radius_m,
        min_plant_mw=min_plant_mw,
        area_latlon=area,
        cache=cache,
        refresh=refresh,
        progress=progress,
        cancelled=cancelled,
        **kwargs,
    )
    for c in summary.checks:
        if c.verdict == osm_check.VERDICT_STATION and not c.osm_name:
            c.osm_name = ui_text.OSM_UNNAMED_STATION.format(osm_type=c.osm_type or "OSM")
    return summary


def osm_cache_path(lines: QgsVectorLayer | None) -> Path | None:
    """Return ``<data file>_osm_check_cache.json`` next to the file of the lines layer.

    None for layers without a file (memory layers, e.g. synthetic data): the cache then lives
    only in memory for this check.
    """
    if lines is None:
        return None
    path = Path(lines.source().split("|")[0])
    if not path.is_file():
        return None
    return path.with_name(f"{path.stem}_osm_check_cache.json")


class OsmCheckTask(QgsTask):
    """The OSM check in a background thread, so QGIS does not freeze while Overpass answers.

    ``run`` (worker thread) calls ``work(progress, cancelled)`` – :func:`check_dead_ends_osm`,
    which only reads the graph – and keeps its result or exception; ``finished`` (main thread)
    hands them to ``done(summary, error)``, where the panel changes the graph and redraws the
    layers. The progress bar of QGIS shows ``setProgress``.

    "Przerwij" calls :meth:`abandon` and does not wait: the query already sent to Overpass keeps
    running in the worker thread, but its answer is dropped – ``cache`` is closed (nothing more
    is written to the file) and ``done`` is never called (no change to the network, no log line).
    """

    def __init__(
        self, description: str, work: Callable, done: Callable, cache: OsmCache | None = None
    ) -> None:
        super().__init__(description, QgsTask.CanCancel)
        self.work, self.done, self.cache = work, done, cache
        self.summary: osm_check.CheckSummary | None = None
        self.error: Exception | None = None
        #: set by :meth:`abandon` in the main thread; read only there (``finished``)
        self.abandoned = False

    def run(self) -> bool:
        try:
            self.summary = self.work(self._progress, self.isCanceled)
        except Exception as exc:  # noqa: BLE001 – reported in the panel, not raised in a thread
            self.error = exc
            return False
        return True

    def _progress(self, share: float) -> None:
        """Move the progress bar, unless the check was cancelled."""
        if not self.isCanceled():
            self.setProgress(100.0 * share)

    def abandon(self) -> None:
        """Give the check up at once ("Przerwij", main thread): its late answer changes nothing."""
        self.abandoned = True
        if self.cache is not None:
            self.cache.close()
        self.cancel()

    def finished(self, _ok: bool) -> None:
        if not self.abandoned:
            self.done(self.summary, self.error)


# --------------------------------------------------------------------------- simulation


def simulate(
    graph: nx.Graph,
    node_ids: list[str],
    supply_rule: bool = True,
    mode: str = cascade.MODE_TOPOLOGICAL,
    alpha: float = 0.2,
    overload: str = cascade.OVERLOAD_REMOVE,
    flow: str = cascade.FLOW_ALL_PAIRS,
    max_steps: int = 50,
) -> cascade.Result:
    """Switch off the given nodes and run the topological or the capacity model.

    Routes always follow line length (``weight`` = metres): the shortest route is the one with
    the fewest kilometres, not the fewest hops.
    """
    scenario = cascade.Scenario(
        mode,
        list(node_ids),
        alpha=alpha,
        max_steps=max_steps,
        supply_rule=supply_rule,
        overload=overload,
        flow=flow,
        compute_efficiency=graph.number_of_nodes() <= 3000,
    )
    return cascade.run_cascade(graph, scenario)


def is_capacity(result: cascade.Result) -> bool:
    """Tell whether the result comes from the capacity model."""
    return result.scenario.mode == cascade.MODE_CAPACITY


def edge_state_at(
    result: cascade.Result, codes: dict[str, str], u: str, v: str, step: int
) -> tuple[str, float | None]:
    """State code and load ratio L/C of one connection after wave ``step``.

    ``codes`` are node state codes after the same wave.
    """
    st = result.edge_state[cascade.edge_key(u, v)]
    ratio = None
    if is_capacity(result):
        hist = st.get("ratio_steps") or []
        ratio = hist[min(step, len(hist) - 1)] if hist else None
    fs = st.get("failed_step")
    if fs is not None and fs <= step:
        return ("initial" if fs == 0 else "overload_off"), None
    if codes[u] == "nosource" or codes[v] == "nosource":
        return "nosource", ratio
    if codes[u] == "cut" or codes[v] == "cut":
        return "cut", ratio
    if ratio is not None and ratio > 1.0 + cascade.EPS:
        return "overloaded", ratio
    return "ok", ratio


def _finite(x: float | None) -> float | None:
    """Round a load ratio for a layer/CSV; infinity (L(0) = 0 overloaded) becomes 9999."""
    if x is None:
        return None
    return 9999.0 if x == float("inf") else round(x, 4)


def show_wave(
    layers: dict[str, QgsVectorLayer], graph: nx.Graph, result: cascade.Result, step: int
) -> None:
    """Rewrite the state fields of ``state_nodes`` / ``state_edges`` for wave ``step`` (slider)."""
    codes = {n: cascade.node_state_at(st, step) for n, st in result.node_state.items()}
    ln = layers.get("state_nodes")
    if ln is not None:
        idx = {k: ln.fields().indexOf(k) for k in ("state", "state_label", "sym", "wave")}
        changes = {}
        for f in ln.getFeatures():
            n = str(f["node_id"])
            code = codes[n]
            sym = "boundary" if (code == "ok" and graph.nodes[n]["kind"] == "boundary") else code
            changes[f.id()] = {
                idx["state"]: code,
                idx["state_label"]: ui_text.STATE_LABELS[code],
                idx["sym"]: sym,
                idx["wave"]: step,
            }
        ln.dataProvider().changeAttributeValues(changes)
        ln.triggerRepaint()
    le = layers.get("state_edges")
    if le is not None:
        idx = {k: le.fields().indexOf(k) for k in ("state", "load_ratio", "wave")}
        changes = {}
        for f in le.getFeatures():
            code, ratio = edge_state_at(result, codes, str(f["from_node"]), str(f["to_node"]), step)
            changes[f.id()] = {
                idx["state"]: code,
                idx["load_ratio"]: _finite(ratio),
                idx["wave"]: step,
            }
        le.dataProvider().changeAttributeValues(changes)
        le.triggerRepaint()


def state_layers(
    graph: nx.Graph,
    result: cascade.Result,
    crs: QgsCoordinateReferenceSystem,
    after: Centrality | None = None,
) -> dict[str, QgsVectorLayer]:
    """Create the failure layers for one result (group *NetCascade – awaria: …*).

    ``state_nodes`` (*Awaria – stan węzłów*): every node with ``state`` (``initial`` / ``cut``
    / ``nosource`` / ``ok``), ``state_label``, ``sym`` (symbol: the state, or ``boundary`` for
    supplied boundary nodes), ``failed_step``, ``cut_step``, ``component_id``, betweenness and
    closeness before / after / difference and ``wave``. Supplied stations are not drawn here
    (the measure layers show them).
    ``state_edges`` (*Awaria – stan połączeń*): every connection with ``state`` (``ok`` /
    ``initial`` / ``overload_off`` / ``overloaded`` / ``cut`` / ``nosource``) and, in the
    capacity model, ``load_ratio`` (L/C), ``load_0``, ``capacity``, ``max_load_ratio``,
    ``failed_step``, ``overload_step``, ``zero_load``.
    With ``after``: measure layers ``state_bc`` / ``state_cc`` (after the failure) and
    ``state_bc_before`` / ``state_cc_before`` (before, same legend – ``measure_layers``).
    """
    ln = _mem_layer(
        "Point",
        ui_text.LAYER_NAMES["state_nodes"],
        crs,
        [
            ("node_id", QVariant.String),
            ("kind", QVariant.String),
            ("name", QVariant.String),
            ("role", QVariant.String),
            ("state", QVariant.String),
            ("state_label", QVariant.String),
            ("sym", QVariant.String),
            ("failed_step", QVariant.Int),
            ("cut_step", QVariant.Int),
            ("component_id", QVariant.Int),
            ("bc_before", QVariant.Double),
            ("bc_after", QVariant.Double),
            ("bc_delta", QVariant.Double),
            ("cc_before", QVariant.Double),
            ("cc_after", QVariant.Double),
            ("cc_delta", QVariant.Double),
            ("wave", QVariant.Int),
        ],
    )
    last = result.n_steps
    rows = []
    codes: dict[str, str] = {}
    for n, d in graph.nodes(data=True):
        st = result.node_state[n]
        code = node_state_code(st)
        codes[n] = code
        rows.append(
            (
                QgsGeometry.fromPointXY(QgsPointXY(d["x"], d["y"])),
                [
                    n,
                    d["kind"],
                    d.get("name", ""),
                    d.get("role"),
                    code,
                    ui_text.STATE_LABELS[code],
                    "boundary" if (code == "ok" and d["kind"] == "boundary") else code,
                    st.get("failed_step"),
                    st.get("cut_step"),
                    st.get("component_id"),
                    *_bc_fields(d, n, after),
                    *_cc_fields(d, n, after),
                    last,
                ],
            )
        )
    # drawing order = feature order: the most important states last, i.e. on top
    sym_idx = [f.name() for f in ln.fields()].index("sym")
    rows.sort(key=lambda row: styles.STATE_DRAW_ORDER.index(row[1][sym_idx]))
    _add(ln, rows)
    styles.apply_state_node_style(ln)
    ln.setAbstract(ui_text.LAYER_ABSTRACTS["state_nodes"])

    le = _mem_layer(
        "MultiLineString",
        ui_text.LAYER_NAMES["state_edges"],
        crs,
        [
            ("edge_id", QVariant.String),
            ("from_node", QVariant.String),
            ("to_node", QVariant.String),
            ("state", QVariant.String),
            ("length_m", QVariant.Double),
            ("wave", QVariant.Int),
            ("load_ratio", QVariant.Double),
            ("load_0", QVariant.Double),
            ("capacity", QVariant.Double),
            ("max_load_ratio", QVariant.Double),
            ("failed_step", QVariant.Int),
            ("overload_step", QVariant.Int),
            ("zero_load", QVariant.Bool),
        ],
    )
    rows = []
    for u, v, d in graph.edges(data=True):
        code, ratio = edge_state_at(result, codes, u, v, last)
        st = result.edge_state[cascade.edge_key(u, v)]
        rows.append(
            (
                _edge_geometry(d),
                [
                    f"{u}–{v}",
                    u,
                    v,
                    code,
                    round(d["length_m_sum"], 1),
                    last,
                    _finite(ratio),
                    st.get("load_0"),
                    st.get("capacity"),
                    _finite(st.get("max_load_ratio")),
                    st.get("failed_step"),
                    st.get("overload_step"),
                    st.get("zero_load"),
                ],
            )
        )
    _add(le, rows)
    styles.apply_state_edge_style(le)
    le.setAbstract(
        ui_text.LAYER_ABSTRACTS["state_edges_capacity" if is_capacity(result) else "state_edges"]
    )
    out = {"state_nodes": ln, "state_edges": le}
    if after is not None:
        out.update(measure_layers(graph, result, after, crs, "state_bc"))
        if after.closeness:
            out.update(measure_layers(graph, result, after, crs, "state_cc"))
    return out


def _cc_fields(d: dict, n: str, after: Centrality | None) -> list:
    """Return closeness [before, after, after - before] of one node (None where not defined)."""
    before = d.get("closeness")
    a = None if after is None else after.closeness.get(n)
    if a is None:
        return [before, None, None]
    a = round(a, 6)
    return [before, a, None if before is None else round(a - before, 6)]


def _bc_fields(d: dict, n: str, after: Centrality | None) -> list:
    """Return betweenness [before, after, after - before] of one node (None for switched-off nodes)."""
    before = d.get("bc")
    if after is None:
        return [before, None, None]
    a = after.betweenness.get(n)
    if a is None:  # failed node: not in the damaged network
        return [before, None, None]
    a = round(a, 6)
    return [before, a, None if before is None else round(a - before, 6)]


def cut_station_names(graph: nx.Graph, result: cascade.Result) -> list[str]:
    """Names (or ids) of stations cut from every source, sorted."""
    out = []
    for n, st in result.node_state.items():
        if graph.nodes[n]["kind"] == "station" and node_state_code(st) == "cut":
            out.append(graph.nodes[n].get("name") or n)
    return sorted(out)


# --------------------------------------------------------------------------- output


def output_folder(root: Path, initial: list[str]) -> Path:
    """``<root>/<YYYYmmdd_HHMM>_awaria_<ids>``."""
    ids = "_".join(initial[:3]).replace("/", "-")[:40]
    return root / f"{datetime.now().strftime('%Y%m%d_%H%M')}_awaria_{ids}"


def save_outputs(
    folder: Path,
    layers: dict[str, QgsVectorLayer],
    graph: nx.Graph,
    result: cascade.Result,
    report: BuildReport,
    params: BuildParams,
    extra: dict[str, Any],
    after: Centrality | None = None,
) -> list[Path]:
    """Write results.gpkg, tables, run_metadata.json and the charts into ``folder``.

    ``layers``: everything that goes into ``results.gpkg`` (the panel passes the network
    layers and the failure layers; the GPKG layer name is the dict key, e.g. ``state_nodes``).
    ``extra``: panel information added to the metadata (input layer names, role field, CRS,
    project file, how the failed stations were chosen). Returns the written paths.
    """
    folder.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    gpkg = folder / "results.gpkg"
    ctx = QgsProject.instance().transformContext()
    for i, (key, layer) in enumerate(layers.items()):
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = "GPKG"
        opts.layerName = key
        opts.actionOnExistingFile = (
            QgsVectorFileWriter.CreateOrOverwriteFile
            if i == 0
            else QgsVectorFileWriter.CreateOrOverwriteLayer
        )
        err = QgsVectorFileWriter.writeAsVectorFormatV3(layer, str(gpkg), ctx, opts)
        if err[0] != QgsVectorFileWriter.NoError:
            logger.error("Zapis warstwy %s nie powiódł się: %s", key, err)
    written.append(gpkg)

    rows = []
    for n, st in result.node_state.items():
        d = graph.nodes[n]
        rows.append(
            {
                "node_id": n,
                "kind": d["kind"],
                "name": d.get("name", ""),
                "role": d.get("role"),
                "state": node_state_code(st),
                "failed_step": st.get("failed_step"),
                "cut_step": st.get("cut_step"),
                "component_id": st.get("component_id"),
                **dict(
                    zip(("bc_before", "bc_after", "bc_delta"), _bc_fields(d, n, after), strict=True)
                ),
                **dict(
                    zip(("cc_before", "cc_after", "cc_delta"), _cc_fields(d, n, after), strict=True)
                ),
                "degree": graph.degree(n),
            }
        )
    with (folder / "node_states.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    written.append(folder / "node_states.csv")

    if is_capacity(result):
        with (folder / "waves.csv").open("w", newline="", encoding="utf-8") as fh:
            table = result.steps_table()
            w = csv.DictWriter(fh, fieldnames=list(table[0].keys()))
            w.writeheader()
            w.writerows(table)
        written.append(folder / "waves.csv")
        erows = []
        for (u, v), st in result.edge_state.items():
            hist = st.get("ratio_steps") or []
            erows.append(
                {
                    "from_node": u,
                    "to_node": v,
                    "load_0": st.get("load_0"),
                    "capacity": st.get("capacity"),
                    "failed_step": st.get("failed_step"),
                    "overload_step": st.get("overload_step"),
                    "zero_load": st.get("zero_load"),
                    "max_load_ratio": _finite(st.get("max_load_ratio")),
                    **{f"ratio_wave_{i}": _finite(r) for i, r in enumerate(hist)},
                }
            )
        with (folder / "edge_states.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(erows[0].keys()))
            w.writeheader()
            w.writerows(erows)
        written.append(folder / "edge_states.csv")

    meta = {
        "initial_nodes": result.scenario.initial_nodes,
        "initial_names": [
            graph.nodes[n].get("name") or n for n in result.scenario.initial_nodes if n in graph
        ],
        "supply_rule": result.scenario.supply_rule,
        # active / off / no_sources: with anything but "active" nobody is counted as cut
        "supply_rule_status": result.supply_status,
        "supply_rule_note": ui_text.SUPPLY_NOTES.get(result.supply_status),
        "scenario": result.scenario.as_dict(),
        "n_waves": result.n_steps,
        "stop_reason": result.stop_reason,
        # connections with L(0) = 0 of the network before the failure (capacity model)
        "zero_load": cascade.zero_load_counts(result) if is_capacity(result) else None,
        "final_metrics": result.final_metrics(),
        "cut_stations": cut_station_names(graph, result),
        # the area polygon itself is not copied (thousands of vertices): its layer is in ``extra``
        "build_params": {
            **{k: v for k, v in asdict(params).items() if k != "boundary"},
            "boundary": None if params.boundary is None else f"{len(params.boundary)} ring(s)",
        },
        "build_report": asdict(report),
        "centrality": {
            "definition": "betweenness: normalised, length-weighted, per component",
            "approximate": None if after is None else after.approximate,
        },
        "legend_classes": {
            "rule": "Jenks, 5 classes, on the values before and after the failure together; "
            "the layers *_before use the same limits",
            **{
                key: styles.class_limits(layers[key])
                for key in ("state_bc", "state_bc_before", "state_cc", "state_cc_before")
                if key in layers
            },
        },
        "input_hash": cascade.graph_hash(graph),
        "timestamp": result.timestamp,
        "model_note": ui_text.MODEL_DISCLAIMER,
        **extra,
    }
    (folder / "run_metadata.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    written.append(folder / "run_metadata.json")
    # the same charts as the tabs of the chart window, with titles
    for item in charts.chart_items(graph, result, after):
        written += charts.save(item.make(True), folder / "figures" / item.file)
    return written
