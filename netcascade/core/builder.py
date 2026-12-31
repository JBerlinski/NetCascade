"""Step 1 of the plugin: build the network graph from line geometries and station points.

Where it sits
-------------
``dock_widget._build`` → ``runner.read_lines`` / ``runner.read_stations`` (QGIS features →
plain coordinates) → :func:`build_network` (this module) → graph + :class:`BuildReport`.
The graph is then annotated with betweenness (``runner.annotate_centrality``), drawn as the
layers *Sieć – węzły* / *Sieć – połączenia* and used by every later step (OSM check, failure).
No QGIS or GIS library here: only coordinates in a metric CRS (metres), so it is tested
with plain pytest (``tests/test_builder.py``).

Why the graph is built from the *lines*
-------------------------------------------------
The stations layer alone does not say what is connected to what: in OpenStreetMap
substations are points or areas and the lines (``power=line`` ways) meet each other at
pylons and branch points, not only at stations. The topology therefore comes from where the
lines end, and topology is the condition of any network analysis. The graph is
a spatial graph (Barthélemy 2011): nodes with coordinates, edges with a length. Steps in the order
of :func:`build_network`, each with the data problem it solves and the test that checks it
(``tests/test_builder.py``):

0. **Source plants and their buffer** (only when ``source_buffer_m`` is set – profile
   "energia"): around every source plant a buffer of ``source_buffer_m`` is measured from its
   outline (``StationInput.outline``, layer ``plant_areas``) or, without one, from its point.
   Every other object of the stations layer whose point lies in it is *absorbed* into the plant
   node (``absorbed`` on the node, ``BuildReport.absorbed``), and every line end lying in it is
   moved onto the plant. Problem: in OSM the lines of a big plant end at its own switchyard or
   at the edge of its large area, hundreds of metres from the plant point (Dolna Odra: 233 m),
   so with point snapping the plant is not in the graph and is not a source. The role is the
   plant's own (no roles copied from absorbed objects); a source is never absorbed. Other
   stations are unchanged: points and ``snap_tolerance_m``. Tests:
   ``test_source_buffer_aggregates_objects_and_line_ends_into_the_plant`` and the two next ones.
1. **Snap** every line end to the nearest station point within ``snap_tolerance_m``
   (the end is moved exactly onto the station). Problem: an OSM line ends at the gate of
   the substation, while the station point is the centroid of the substation area, tens to
   ~150 m away (raw OSM: 150 m). The value is an own assumption, tuned on the raw OSM
   data: with 50 m the big substations lose most of their lines. Test:
   ``test_snapping_gaps_and_junction_contraction``.

   With the area polygon the line ends lying on its boundary (the cut points) are
   fixed before this step: steps 1-3 do not move them (``n_ends_on_boundary``). Problem: with a
   30 m gap tolerance a cut end close to a branch point or to a parallel line was moved away from
   the border, and a line leaving the area could vanish. Test:
   ``test_boundary_from_area_polygon_keeps_cut_ends_in_place``.
2. **Patch gaps**: only *free* ends move (not snapped to a station and not
   already meeting another line end). A free end closer than ``gap_tolerance_m`` to another
   line end is moved onto it. Problem: digitising gaps – lines that stop short of the line
   they feed (undershoots). Ends that already meet another end stay put,
   otherwise real road junctions 20-30 m apart would be glued together. Tests:
   ``test_snapping_gaps_and_junction_contraction``,
   ``test_gap_patching_does_not_glue_real_junctions_together``.
3. **Un-noded T-junctions**: a free end lying within ``gap_tolerance_m`` of the
   *middle* of another line is moved onto that line, and that line is split there, so the
   T becomes a real branch point. Problem: in OSM a branch line often ends on another way
   without a shared node, so the two do not touch topologically. Test:
   ``test_free_end_on_the_middle_of_another_line_becomes_a_junction``.
4. **Raw graph**: every line end becomes a node keyed by coordinates rounded to
   ``coord_precision`` decimals (0.1 m), every line an edge (a ``MultiGraph``, so parallel
   lines survive until step 7). A line whose two ends meet in one node is dropped
   (``n_lines_same_node``: e.g. a line inside one substation – in raw OSM about half of the
   lines are such short pieces inside substation areas).
5. **Classify** every node (``kind``):

   Sources and the rest follow Albert et al. (2004): generating stations are sources, a
   station is supplied when a path of lines leads to a source.

   * ``station`` with ``origin = stations_layer``: a station point is within
     ``snap_tolerance_m``; takes ``station_id``, ``name`` and ``role`` (``source`` if the
     role field says plant/source) from that point. One station point is assigned to one
     node only: the nearest of the nodes for which it is the nearest station point (a node
     lying on the point has distance 0). Test:
     ``test_station_goes_to_the_nearest_node_not_to_a_t_join_met_first``.
   * ``boundary``: a dead end (one neighbour) where a line was cut by the border of the study
     area. Problem: the data are cut out of a larger system, so the line continues to a
     neighbouring region (own assumption: a line cut by the border of the study area is fed from
     outside); the node stands for supply from outside the area and is a source when
     ``boundary_as_source``. Which dead ends:

     - **the area polygon is given** (``boundary``, layer ``region`` of the download script):
       the dead end lies on its boundary within ``boundary_tolerance_m`` (0.1 m). The download
       script clips the lines to this very polygon, so every cut point lies on it (29 cut points
       of the raw data within 0.03 m) and a line ending anywhere else ends inside the area;
     - **fallback, no polygon** (synthetic data, other files): the dead end lies in the strip
       ``boundary_margin_pct`` (4 %) of the width/height along the bounding rectangle of the
       line ends – the rectangle is not the border, so this is only a guess.

     Pass-through vertices (two neighbours) are *not* boundary nodes: they would become fake
     sources. ``BuildReport.boundary_rule`` says which rule worked. Tests:
     ``test_boundary_nodes_can_be_sources_and_failure_cuts_stations``,
     ``test_boundary_from_area_polygon_*``.
   * ``station`` with ``origin = line_end`` ("stacja bez nazwy"): a dead end
     inside the area with no station point nearby. Problem: a high-voltage line does not end
     in a field – the station is missing from the stations layer or lies beyond the tolerance.
     Treated as a station that supplies nothing (``role = transit``); the OSM check can later
     name it or turn it into a junction. Test:
     ``test_interior_dead_end_is_an_unnamed_station_not_a_source``.
   * ``junction``: everything else (pylons, branch points).
6. **Contract** junctions with exactly two neighbours and two edges: the two edges become
   one (geometry parts and ``line_ids`` concatenated, lengths added). Problem: every OSM
   pylon or joint of two ways is a vertex; removing a degree-2 vertex changes neither
   connectivity nor path lengths (own assumption: the two edges are joined and their lengths
   added, so every route through the vertex keeps its length). What is
   left: stations, boundary nodes and real branch points. Test:
   ``test_snapping_gaps_and_junction_contraction``.
7. **Simple graph**: parallel lines between the same two nodes become one *connection*
   (``n_edges`` > 1, ``length_m`` = the shortest, ``length_m_sum`` = all of them). Problem:
   double-circuit and parallel lines are separate OSM ways; for the supply rule only the
   existence of a connection matters. Test: ``test_parallel_lines_and_self_loops``.
   ``weight`` = ``length_m`` and is the distance used by every shortest-path computation
   (betweenness, closeness, capacity loads): the shortest route is the one with fewest km
   (spatial network, Barthélemy 2011; Latora and Marchiori 2001).

   7c. **Contract again on the simple graph** (:func:`contract_chain_junctions`; after
   step 7b): step 6 sees the multigraph, so a junction where one line goes on as several
   parallel lines (degree 3+ there) stays, and after step 7 it is a junction with two
   neighbours – a pylon splitting one connection in two. Every junction with two neighbours
   is now removed (never a station or a boundary node), repeated until nothing changes; the
   chain gets ``length_m`` = sum of the shortest parallel lines of its parts, ``length_m_sum``
   = sum of all, ``n_edges`` = the smaller number of parallel lines. If its two ends are already
   connected, it is joined to that connection by the rule of step 7 (no multi-edge). The OSM
   check calls it again after its changes. Problem found on the test of the whole of Poland
   (30.11.2026): 24 such nodes out of 309 in zachodniopomorskie. Tests:
   ``test_one_line_into_three_parallel_lines_and_back_is_one_connection`` and the next ones.
8. **Readable ids**: matched stations keep the id from the stations layer (e.g. ``OSM0006`` =
   Morzyczyn in the raw OSM data); unnamed stations get ``X0001``…, boundary nodes
   ``B0001``…, junctions ``J0001``… (numbered in sorted order, so ids are stable for the
   same input).
9. **Components without any station are dropped** (:func:`drop_stationless_components`;
   done just before step 8, so the ids stay dense):
   a component made of boundary nodes and junctions only, e.g. a short piece of a line that runs
   along the border and enters the area for a few hundred metres (cut twice: two boundary nodes,
   nothing in between). It is not a part of the network of the area, and as two "sources" it
   would only add components. Counted in the report (``n_stationless_*``) and the log; the OSM
   check calls it again after its changes. Not to be confused with components *with* stations
   but without a source: those stay and are marked ``nosource``. Test:
   ``test_components_without_stations_are_dropped``.

All tolerances are working assumptions tuned to OSM data quality (profile defaults in
``profiles.py``; power: snap 150 m for raw OSM). Everything the builder changed is
counted in :class:`BuildReport` and printed in the panel log ("nic po cichu").
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import networkx as nx

from netcascade.core.area import Area

KIND_STATION = "station"
KIND_BOUNDARY = "boundary"
KIND_JUNCTION = "junction"

#: how a node came to be a station
ORIGIN_LAYER = "stations_layer"  # matched to a point of the stations layer
ORIGIN_LINE_END = "line_end"  # a line ends inside the area with no station nearby

Coord = tuple[float, float]

#: a dead end closer than this to the area boundary is a boundary node: the smallest
#: value that keeps every cut point of the raw zachodniopomorskie lines on the ``region``
#: polygon (largest distance 0.028 m), rounded up to the precision of the node coordinates
#: (``coord_precision`` = 0.1 m); the nearest line end that is not a cut point lies 18.7 m away
BOUNDARY_TOLERANCE_M = 0.1


@dataclass
class LineInput:
    """One input line: id, vertex coordinates (metric CRS) and attributes.

    Made by ``runner.read_lines`` (longest part of a multi-part feature) or by
    ``synthetic.generate``. ``attrs`` are copied from the layer and kept on the edge.
    ``n_skipped_parts`` / ``skipped_length_m``: the other parts of a multi-part feature, which
    are not used (counted in :class:`BuildReport` and the log).
    """

    id: str
    coords: list[Coord]
    attrs: dict[str, Any] = field(default_factory=dict)
    n_skipped_parts: int = 0
    skipped_length_m: float = 0.0


@dataclass
class StationInput:
    """One station point (polygon stations are turned into their centroid by the runner).

    ``is_source`` comes from the role field chosen in the panel (``runner.pick_role_field``):
    ``power=plant`` / ``source`` / ``elektrownia``… (``ui_text.SOURCE_VALUES``).
    ``outline``: rings of the station area (exterior rings and holes of every polygon part),
    used only for source stations – the buffer of step 0 is measured from it.
    """

    id: str
    x: float
    y: float
    name: str = ""
    is_source: bool = False
    attrs: dict[str, Any] = field(default_factory=dict)
    outline: list[list[Coord]] | None = None


@dataclass
class BuildReport:
    """What happened while building the network (printed in the log, saved in run_metadata.json).

    ``n_lines_used`` / ``n_lines``: lines that became edges (the rest had both ends in one node).
    ``n_line_ends_snapped``: ends moved onto a station; ``n_gaps_patched``: ends moved onto
    another line end; ``n_t_joins``: ends joined to the middle of another line.
    ``n_stations_matched`` / ``n_stations``: station points that got a graph node;
    ``unmatched_station_ids``: points with no line end within the snapping tolerance (they
    are not in the graph at all). ``n_junctions_contracted``: degree-2 junctions removed.
    ``n_station_nodes`` includes the unnamed stations (``n_unnamed_stations``).
    ``n_sources``: nodes with ``role = source`` (plants + boundary nodes when they are sources).
    The OSM check updates the node counts afterwards (``dock_widget._check_osm``).
    Step 0: ``absorbed`` – objects of the stations layer aggregated into the node of a
    source plant (``source_id``, ``source_name``, ``station_id``, ``name``, ``power``,
    ``dist_m`` to the plant outline or point, ``in_outline``); ``sources_without_outline`` – source
    plants whose buffer was measured from their point; ``n_ends_in_source_area`` – line ends lying
    in a source buffer, moved onto the plant.
    Multi-part input lines: ``n_multipart_lines`` features had more than one part,
    ``n_parts_skipped`` parts of them (``skipped_parts_length_km``) were not used – only the
    longest part of each feature becomes a line.
    Step 7b: ``n_merge_groups`` groups of nodes joined by connections not longer than
    ``junction_merge_m`` became one node each; ``n_nodes_merged`` nodes disappeared,
    ``n_connections_inside_merged`` connections (``merged_length_km``) lay inside the groups.
    Boundary nodes: ``boundary_rule`` = ``area`` (dead end on the boundary of the area
    polygon, within ``boundary_tolerance_m``) or ``margin`` (fallback without a polygon: strip of
    ``boundary_margin_pct`` along the data rectangle); ``n_ends_on_boundary`` line ends lay on the
    boundary and were fixed in steps 1-3. Step 9: ``n_stationless_components``
    components without any station (``n_stationless_nodes`` nodes, ``stationless_length_km``)
    were dropped. Step 7c: ``n_junctions_contracted_simple`` junctions with two
    neighbours in the simple graph (left by step 6 next to parallel lines) were removed;
    ``n_junctions_contracted_after_osm`` – the same after the OSM check (set by the panel);
    ``n_station_loops_after_osm`` / ``station_loops_km_after_osm`` – connections of a dead end to
    the station it was joined to by the OSM check, dropped as loops inside the station.
    """

    n_lines: int = 0
    n_lines_used: int = 0
    n_lines_same_node: int = 0
    n_stations: int = 0
    n_stations_matched: int = 0
    unmatched_station_ids: list[str] = field(default_factory=list)
    n_line_ends_snapped: int = 0
    n_gaps_patched: int = 0
    n_t_joins: int = 0
    n_nodes_raw: int = 0
    n_junctions_contracted: int = 0
    n_station_nodes: int = 0
    n_boundary_nodes: int = 0
    n_junction_nodes: int = 0
    n_unnamed_stations: int = 0
    unnamed_station_coords: list[tuple[float, float]] = field(default_factory=list)
    n_edges: int = 0
    n_components: int = 0
    n_sources: int = 0
    total_length_km: float = 0.0
    source_buffer_m: float | None = None
    absorbed: list[dict[str, Any]] = field(default_factory=list)
    sources_without_outline: list[str] = field(default_factory=list)
    n_ends_in_source_area: int = 0
    n_multipart_lines: int = 0
    n_parts_skipped: int = 0
    skipped_parts_length_km: float = 0.0
    junction_merge_m: float | None = None
    n_merge_groups: int = 0
    n_nodes_merged: int = 0
    n_connections_inside_merged: int = 0
    merged_length_km: float = 0.0
    boundary_rule: str = ""
    n_ends_on_boundary: int = 0
    boundary_tolerance_m: float | None = None
    boundary_margin_pct: float | None = None
    n_stationless_components: int = 0
    n_stationless_nodes: int = 0
    stationless_length_km: float = 0.0
    n_junctions_contracted_simple: int = 0
    n_junctions_contracted_after_osm: int = 0
    n_station_loops_after_osm: int = 0
    station_loops_km_after_osm: float = 0.0


@dataclass
class BuildParams:
    """Tolerances (working assumptions), set in the panel (step 1); defaults from the profile."""

    #: a line end closer than this to a station point is snapped onto it
    snap_tolerance_m: float = 50.0
    #: line ends closer than this to another line end, or to the middle of another
    #: line, are joined (OSM-derived data needs tens of metres: a line ending 30 m short
    #: of the line it feeds)
    gap_tolerance_m: float = 30.0
    #: fallback without ``boundary``: width of the strip along the data extent where
    #: dead ends are boundary nodes (0.04 = 4 %)
    boundary_margin_pct: float = 0.04
    #: rings of the study area polygon in the same CRS (layer ``region``); ``None`` =
    #: fallback to the margin strip
    boundary: list[list[Coord]] | None = None
    #: a dead end closer than this to the boundary of ``boundary`` is a boundary node; 0.1 m =
    #: the largest distance of a cut point of the raw data (0.028 m) rounded up
    boundary_tolerance_m: float = BOUNDARY_TOLERANCE_M
    #: boundary nodes get role ``source`` (supply from outside the area)
    boundary_as_source: bool = True
    #: decimals of the coordinates used as node keys (1 = 0.1 m): ends closer than that are one node
    coord_precision: int = 1
    #: step 0: radius of the buffer around every source plant (from its outline, or
    #: from its point when it has none); objects of the stations layer and line ends inside it
    #: belong to the plant node. ``None`` = step 0 off
    source_buffer_m: float | None = None
    #: step 7b: connections not longer than this are contracted, so the nodes of one
    #: complex intersection (roundabout, crossing of divided roads) become one node
    #: ("node consolidation", Boeing 2025). ``None`` = off (profile "drogi": on)
    junction_merge_m: float | None = None


# --------------------------------------------------------------------------- helpers


class _Grid:
    """Minimal spatial hash for nearest-point queries within a radius.

    Points are put into square cells of size ``cell``; a query only looks at the cells
    within ``radius``. Keeps the builder fast without a GIS spatial index.
    """

    def __init__(self, points: list[Coord], cell: float) -> None:
        self.cell = max(cell, 1e-6)
        self.points = points
        self.cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        for i, (x, y) in enumerate(points):
            self.cells[self._key(x, y)].append(i)

    def _key(self, x: float, y: float) -> tuple[int, int]:
        return (int(math.floor(x / self.cell)), int(math.floor(y / self.cell)))

    def nearest(self, x: float, y: float, radius: float) -> tuple[int | None, float]:
        """Return (index, distance) of the nearest point within ``radius``."""
        cx, cy = self._key(x, y)
        r = int(math.ceil(radius / self.cell))
        best, best_d = None, radius
        for i in range(cx - r, cx + r + 1):
            for j in range(cy - r, cy + r + 1):
                for idx in self.cells.get((i, j), ()):
                    px, py = self.points[idx]
                    d = math.hypot(px - x, py - y)
                    if d <= best_d:
                        best, best_d = idx, d
        return best, best_d


def _nearest_on_polyline(
    x: float, y: float, coords: list[Coord]
) -> tuple[float, int, float, Coord]:
    """Return (distance, segment index, t, point) of the nearest point on the polyline."""
    best = (math.inf, -1, 0.0, (x, y))
    for i, (a, b) in enumerate(zip(coords, coords[1:], strict=False)):
        dx, dy = b[0] - a[0], b[1] - a[1]
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / seg2))
        px, py = a[0] + t * dx, a[1] + t * dy
        d = math.hypot(px - x, py - y)
        if d < best[0]:
            best = (d, i, t, (px, py))
    return best


def _in_rings(x: float, y: float, rings: list[list[Coord]]) -> bool:
    """Tell whether (x, y) lies inside the area (even-odd rule over all rings, holes included)."""
    inside = False
    for ring in rings:
        for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1], strict=False):
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
    return inside


def _dist_to_area(x: float, y: float, s: StationInput) -> float:
    """Distance from (x, y) to the station area: 0 inside the outline, else to its edge.

    A station without an outline is its point.
    """
    if not s.outline:
        return math.hypot(s.x - x, s.y - y)
    if _in_rings(x, y, s.outline):
        return 0.0
    return min(_nearest_on_polyline(x, y, ring + ring[:1])[0] for ring in s.outline)


def _length(coords: list[Coord]) -> float:
    return sum(
        math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(coords, coords[1:], strict=False)
    )


def _merge_rank(d: dict[str, Any]) -> tuple[int, int]:
    """Order of the nodes of a merged group (step 7b): the first keeps its id, name and kind.

    Sources first, then stations from the stations layer, other stations, boundary nodes,
    junctions.
    """
    kind = {KIND_STATION: 0, KIND_BOUNDARY: 1, KIND_JUNCTION: 2}[d["kind"]]
    return (0 if d["role"] == "source" else 1, kind if d.get("station_id") else kind + 3)


def _merge_junctions(g: nx.Graph, tolerance: float, report: BuildReport) -> nx.Graph:
    """Step 7b: contract all connections with ``length_m <= tolerance``.

    Each group of nodes joined by such short connections becomes one node: it keeps the id,
    name and kind of its first node by :func:`_merge_rank`, the role ``source`` if any member
    is a source, and lies at the centroid of the group; ``merged`` lists the other members.
    Connections inside a group disappear (counted); connections leaving the group keep their
    geometry and length and are re-attached; parallel ones become one connection as in step 7.
    Only nodes already joined by a connection are merged, so no new link is created (two
    roads crossing on a bridge stay apart).
    """
    short = nx.Graph()
    short.add_nodes_from(g.nodes)
    short.add_edges_from((u, v) for u, v, d in g.edges(data=True) if d["length_m"] <= tolerance)
    groups = [c for c in nx.connected_components(short) if len(c) > 1]
    if not groups:
        return g
    rep_of: dict[Coord, Coord] = {}
    for group in groups:
        members = sorted(group, key=lambda n: (_merge_rank(g.nodes[n]), n))
        head = members[0]
        for n in members:
            rep_of[n] = head
        d = g.nodes[head]
        d["x"] = sum(g.nodes[n]["x"] for n in members) / len(members)
        d["y"] = sum(g.nodes[n]["y"] for n in members) / len(members)
        if any(g.nodes[n]["role"] == "source" for n in members):
            d["role"] = "source"
        d["merged"] = "; ".join(
            str(g.nodes[n].get("station_id") or f"{g.nodes[n]['x']:.1f} {g.nodes[n]['y']:.1f}")
            for n in members[1:]
        )
        report.n_merge_groups += 1
        report.n_nodes_merged += len(members) - 1
    out = nx.Graph()
    for n, d in g.nodes(data=True):
        if rep_of.get(n, n) == n:
            out.add_node(n, **d)
    for u, v, d in g.edges(data=True):
        a, b = rep_of.get(u, u), rep_of.get(v, v)
        if a == b:
            report.n_connections_inside_merged += 1
            report.merged_length_km += d["length_m_sum"] / 1000.0
            continue
        if out.has_edge(a, b):
            s = out.edges[a, b]
            s["line_ids"] = list(s["line_ids"]) + list(d["line_ids"])
            s["parts"] = list(s["parts"]) + list(d["parts"])
            s["length_m_sum"] += d["length_m_sum"]
            s["length_m"] = min(s["length_m"], d["length_m"])
            s["n_edges"] += d["n_edges"]
            s["weight"] = max(s["length_m"], 1e-9)
        else:
            out.add_edge(a, b, **d)
    return out


def drop_stationless_components(g: nx.Graph) -> tuple[int, int, float]:
    """Step 9: remove every component without a node of kind ``station``.

    Returns (components, nodes, km of connections) removed. Called by :func:`build_network` and
    by ``osm_check.apply_checks``; the caller reports the numbers.
    """
    drop = [
        c
        for c in nx.connected_components(g)
        if not any(g.nodes[n]["kind"] == KIND_STATION for n in c)
    ]
    km = sum(d["length_m_sum"] for c in drop for _, _, d in g.subgraph(c).edges(data=True)) / 1000
    for c in drop:
        g.remove_nodes_from(c)
    return len(drop), sum(len(c) for c in drop), km


def _join_parallel(s: dict[str, Any], d: dict[str, Any]) -> None:
    """Add connection ``d`` to the parallel connection ``s`` (the rule of step 7).

    Lines and geometry are concatenated, ``length_m`` = the shorter, ``length_m_sum`` and
    ``n_edges`` are added, ``weight`` = ``length_m``.
    """
    s["line_ids"] = list(s["line_ids"]) + list(d["line_ids"])
    s["parts"] = list(s["parts"]) + list(d["parts"])
    s["length_m_sum"] += d["length_m_sum"]
    s["length_m"] = min(s["length_m"], d["length_m"])
    s["n_edges"] = s.get("n_edges", 1) + d.get("n_edges", 1)
    s["weight"] = max(s["length_m"], 1e-9)


def contract_chain_junctions(g: nx.Graph) -> int:
    """Step 7c: contract junctions with two neighbours in the simple graph, until none is left.

    Step 6 runs on the multigraph, before step 7: a junction where one line goes on as several
    parallel lines (1 line in, 3 out) has degree 4 there and stays; after step 7 it has two
    neighbours and is only a pylon on one connection (found on the test of the whole of Poland,
    30.11.2026, Bieszczady: J2065-J2069 and J2072-J2073). The OSM check changes degrees too
    (``near_station`` re-attaches connections), so ``osm_check.apply_checks`` calls this again.

    Only nodes of kind ``junction`` with exactly two neighbours ``a`` and ``b`` are removed –
    never stations or boundary nodes. The two connections become one *chain*:

    * ``line_ids``, ``parts`` – both, in order (``attrs`` of the first);
    * ``length_m`` = sum of the two ``length_m`` (the shortest route along the chain: each part
      is the shortest of its parallel lines), so ``weight`` = ``length_m`` stays "length of the
      shortest route through the connection" and every shortest path keeps its length;
    * ``length_m_sum`` = sum of the two ``length_m_sum`` (all lines, total km unchanged);
    * ``n_edges`` = the smaller of the two (parallel routes along the whole chain: 1 line then
      3 parallel ones is one route).

    If ``a`` and ``b`` are already connected, the chain is joined to that connection by the rule
    of step 7 (:func:`_join_parallel`; no multi-edge is created), and ``a`` / ``b`` may now have
    two neighbours themselves – so the loop goes on until nothing changes. Nodes are visited in
    sorted order (the same input gives the same graph). Returns the number of nodes removed.
    """
    removed = 0
    todo = sorted((n for n, d in g.nodes(data=True) if d["kind"] == KIND_JUNCTION), key=str)
    while todo:
        again: set[Any] = set()
        for n in todo:
            if n not in g or g.nodes[n]["kind"] != KIND_JUNCTION or g.degree(n) != 2:
                continue
            a, b = sorted(g.neighbors(n), key=str)
            e1, e2 = g.edges[a, n], g.edges[n, b]
            chain = {
                "line_ids": list(e1["line_ids"]) + list(e2["line_ids"]),
                "parts": list(e1["parts"]) + list(e2["parts"]),
                "length_m": e1["length_m"] + e2["length_m"],
                "length_m_sum": e1["length_m_sum"] + e2["length_m_sum"],
                "n_edges": min(e1.get("n_edges", 1), e2.get("n_edges", 1)),
                "attrs": e1.get("attrs", {}),
            }
            chain["weight"] = max(chain["length_m"], 1e-9)
            g.remove_node(n)
            removed += 1
            if g.has_edge(a, b):
                _join_parallel(g.edges[a, b], chain)
                again.update((a, b))  # each lost a neighbour: may have two now
            else:
                g.add_edge(a, b, **chain)
        todo = sorted((n for n in again if n in g and g.nodes[n]["kind"] == KIND_JUNCTION), key=str)
    return removed


# --------------------------------------------------------------------------- pipeline


def build_network(
    lines: list[LineInput], stations: list[StationInput], params: BuildParams | None = None
) -> tuple[nx.Graph, BuildReport]:
    """Run the full pipeline (module docstring, steps 0-9) and return the graph and a report.

    Node attributes: ``kind`` (station/boundary/junction), ``x``, ``y`` (metric CRS),
    ``role`` (``source`` for source stations and, optionally, boundary nodes; else
    ``transit``), ``origin`` (``stations_layer`` / ``line_end`` for stations, ``""`` otherwise),
    ``station_id`` (id from the stations layer or None), ``name``, ``snap_dist_m`` (distance
    of the node to its station point). Added later by other modules: ``osm_check``,
    ``osm_ref`` (OSM check), ``bc``, ``closeness`` (runner.annotate_centrality).
    Edge attributes: ``line_ids`` (ids of the input lines), ``parts`` (list of coordinate
    lists, for drawing), ``length_m`` (shortest parallel line), ``length_m_sum`` (all of
    them), ``weight`` (= ``length_m``, distance for shortest paths), ``n_edges`` (number of
    parallel lines), ``attrs`` (attributes of the first input line).
    """
    p = params or BuildParams()
    report = BuildReport(n_lines=len(lines), n_stations=len(stations))
    # multi-part features: only the longest part was read (runner.read_lines); count the rest
    report.n_multipart_lines = sum(1 for ln in lines if ln.n_skipped_parts)
    report.n_parts_skipped = sum(ln.n_skipped_parts for ln in lines)
    report.skipped_parts_length_km = sum(ln.skipped_length_m for ln in lines) / 1000.0
    # work on copies: the caller's lists are not modified; lines with < 2 vertices are skipped
    work = [
        LineInput(ln.id, list(ln.coords), dict(ln.attrs)) for ln in lines if len(ln.coords) >= 2
    ]

    # 0. source plants and their buffer: every other object of the stations layer whose
    #    point lies within ``source_buffer_m`` of a source plant (outline, or point without one) is
    #    aggregated into that plant (``owner``); the role stays the plant's own (no roles copied).
    report.source_buffer_m = p.source_buffer_m
    buf = p.source_buffer_m
    sources = [i for i, s in enumerate(stations) if s.is_source] if buf is not None else []
    owner: dict[int, int] = {}
    boxes: dict[int, tuple[float, float, float, float]] = {}
    for k in sources:
        s = stations[k]
        pts = [c for ring in s.outline for c in ring] if s.outline else [(s.x, s.y)]
        boxes[k] = (
            min(c[0] for c in pts) - buf,
            min(c[1] for c in pts) - buf,
            max(c[0] for c in pts) + buf,
            max(c[1] for c in pts) + buf,
        )
        if not s.outline:
            report.sources_without_outline.append(s.id)

    def _site(x: float, y: float) -> tuple[int | None, float]:
        """Return the source plant whose buffer holds (x, y) and the distance to it.

        Several buffers: the nearest area wins; a tie (e.g. inside two outlines) goes to the
        plant whose point is nearer, so a source keeps the line ends lying on itself.
        """
        best: tuple[int | None, float, float] = (None, math.inf, math.inf)
        for k in sources:
            x0, y0, x1, y1 = boxes[k]
            if x0 <= x <= x1 and y0 <= y <= y1:
                d = _dist_to_area(x, y, stations[k])
                dp = math.hypot(stations[k].x - x, stations[k].y - y)
                if d <= buf and (d, dp) < best[1:]:
                    best = (k, d, dp)
        return best[0], best[1]

    for i, s in enumerate(stations):
        if s.is_source:
            continue  # a source is never absorbed: every plant keeps its own node
        k, d = _site(s.x, s.y)
        if k is not None:
            owner[i] = k
            src = stations[k]
            report.absorbed.append(
                {
                    "source_id": src.id,
                    "source_name": src.name,
                    "station_id": s.id,
                    "name": s.name,
                    "power": str(s.attrs.get("power") or ""),
                    "dist_m": round(d, 1),
                    "in_outline": bool(src.outline) and d == 0.0,
                }
            )

    # ends on the boundary of the area polygon: the points where the lines were cut by
    #    the border. They are fixed: steps 1-3 do not move them, so each stays a dead end on the
    #    border (before, a cut end 19.5 m from a branch point was glued onto it by step 2 and the
    #    line leaving the area vanished; another was T-joined onto a parallel line 26 m away).
    area = Area(p.boundary) if p.boundary else None
    on_border: set[tuple[int, int]] = set()
    if area is not None:
        on_border = {
            (i, e)
            for i, ln in enumerate(work)
            for e in (0, -1)
            if area.distance(*ln.coords[e]) <= p.boundary_tolerance_m
        }
    report.n_ends_on_boundary = len(on_border)

    # 1. snap line ends to stations. ``snapped`` remembers (line index, end) pairs that are
    #    fixed from now on: 0 = first vertex, -1 = last vertex. A line end in a source buffer
    #    goes to that plant; an end snapped to an absorbed object goes to its plant (step 0).
    st_pts = [(s.x, s.y) for s in stations]
    st_grid = _Grid(st_pts, p.snap_tolerance_m) if stations else None
    snapped: set[tuple[int, int]] = set(on_border)
    if st_grid is not None:
        for i, ln in enumerate(work):
            for end in (0, -1):
                if (i, end) in on_border:
                    continue
                x, y = ln.coords[end]
                idx, _ = _site(x, y) if sources else (None, 0.0)
                if idx is not None:
                    report.n_ends_in_source_area += 1
                else:
                    idx, _ = st_grid.nearest(x, y, p.snap_tolerance_m)
                    idx = owner.get(idx, idx)
                if idx is not None:
                    snapped.add((i, end))
                    if st_pts[idx] != ln.coords[end]:
                        ln.coords[end] = st_pts[idx]
                        report.n_line_ends_snapped += 1

    # 2. patch gaps between line ends. Only *free* ends move: an end that was snapped to a
    #    station, or that already meets another line end, stays where it is (otherwise, in a
    #    dense road network, real junctions 20-30 m apart would be glued together).
    ends = [(i, e) for i in range(len(work)) for e in (0, -1)]
    end_pts = [work[i].coords[e] for i, e in ends]
    end_grid = _Grid(end_pts, max(p.gap_tolerance_m, 1.0))

    def _neighbours(k: int) -> list[tuple[int, float]]:
        i = ends[k][0]
        x, y = end_pts[k]
        cx, cy = end_grid._key(x, y)
        out = []
        for a in range(cx - 1, cx + 2):
            for b in range(cy - 1, cy + 2):
                for idx in end_grid.cells.get((a, b), ()):
                    if ends[idx][0] == i:
                        continue
                    px, py = end_pts[idx]
                    out.append((idx, math.hypot(px - x, py - y)))
        return out

    # an end that already touches another line end (within 1 mm) is part of a real junction
    for k, (i, e) in enumerate(ends):
        if any(d <= 0.001 for _, d in _neighbours(k)):
            snapped.add((i, e))  # meets another line end already: not a free end
    # every remaining free end jumps to the nearest other end within the gap tolerance
    for k, (i, e) in enumerate(ends):
        if (i, e) in snapped:
            continue
        cand = [(d, idx) for idx, d in _neighbours(k) if 0.001 < d <= p.gap_tolerance_m]
        if cand:
            _, best = min(cand)
            work[i].coords[e] = end_pts[best]
            end_pts[k] = end_pts[best]
            snapped.add((i, e))
            report.n_gaps_patched += 1

    # 3. join free line ends (true dead ends) to the middle of another line: T-junctions
    #    that were not noded in the data. Bounding boxes skip lines that are obviously too
    #    far; ``at_end`` excludes the ends of the other line (that case is step 2).
    bboxes = []
    for ln in work:
        xs_, ys_ = [c[0] for c in ln.coords], [c[1] for c in ln.coords]
        bboxes.append((min(xs_), min(ys_), max(xs_), max(ys_)))
    splits: dict[int, list[tuple[int, float, Coord]]] = defaultdict(list)
    tol = p.gap_tolerance_m
    for i, e in ends:
        if (i, e) in snapped:
            continue
        x, y = work[i].coords[e]
        best = None
        for j, (x0, y0, x1, y1) in enumerate(bboxes):
            if j == i or x < x0 - tol or x > x1 + tol or y < y0 - tol or y > y1 + tol:
                continue
            d, seg, t, pt = _nearest_on_polyline(x, y, work[j].coords)
            n_seg = len(work[j].coords) - 1
            at_end = (seg == 0 and t == 0.0) or (seg == n_seg - 1 and t == 1.0)
            if d <= tol and not at_end and (best is None or d < best[0]):
                best = (d, j, seg, t, pt)
        if best is not None:
            _, j, seg, t, pt = best
            work[i].coords[e] = pt
            splits[j].append((seg, t, pt))
            report.n_t_joins += 1
    # split every line that received T-joins at the join points; the first piece keeps the
    # line, the other pieces are appended as new lines with the same id and attributes
    for j, cuts in splits.items():
        coords = work[j].coords
        pieces: list[list[Coord]] = []
        prev_idx, prev_pt = 0, None
        for seg, _t, pt in sorted(cuts):
            piece = ([prev_pt] if prev_pt is not None else []) + coords[prev_idx : seg + 1] + [pt]
            pieces.append(piece)
            prev_idx, prev_pt = seg + 1, pt
        pieces.append([prev_pt] + coords[prev_idx:])
        pieces = [pc for pc in pieces if len(pc) >= 2 and _length(pc) > 0]
        work[j].coords = pieces[0]
        for piece in pieces[1:]:
            work.append(LineInput(work[j].id, piece, dict(work[j].attrs)))

    # 4. raw graph keyed by rounded coordinates
    def key(c: Coord) -> Coord:
        return (round(c[0], p.coord_precision), round(c[1], p.coord_precision))

    g = nx.MultiGraph()
    for ln in work:
        a, b = key(ln.coords[0]), key(ln.coords[-1])
        if a == b:
            report.n_lines_same_node += 1
            continue
        for k_, c in ((a, ln.coords[0]), (b, ln.coords[-1])):
            if k_ not in g:
                g.add_node(k_, x=c[0], y=c[1])
        g.add_edge(
            a,
            b,
            line_ids=[ln.id],
            parts=[list(ln.coords)],
            length_m=_length(ln.coords),
            attrs=ln.attrs,
        )
        report.n_lines_used += 1
    report.n_nodes_raw = g.number_of_nodes()

    # 5. classify. Boundary nodes: dead ends on the boundary of the area polygon;
    #    fallback without a polygon: the margin strip measured on the extent of the line ends,
    #    i.e. of the data, not of the map.
    report.boundary_rule = "area" if area is not None else "margin"
    report.boundary_tolerance_m = p.boundary_tolerance_m if area is not None else None
    report.boundary_margin_pct = None if area is not None else p.boundary_margin_pct
    xs = [d["x"] for _, d in g.nodes(data=True)]
    ys = [d["y"] for _, d in g.nodes(data=True)]
    if xs:
        xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
        mx, my = (xmax - xmin) * p.boundary_margin_pct, (ymax - ymin) * p.boundary_margin_pct
    else:
        xmin = xmax = ymin = ymax = mx = my = 0.0
    # absorbed objects (step 0) are part of their plant node, not stations of their own
    kept = [i for i in range(len(stations)) if i not in owner]
    cls_grid = _Grid([st_pts[i] for i in kept], p.snap_tolerance_m) if kept else None
    # every node looks for its nearest station point within the tolerance; a station point
    # then goes to the *nearest* of the nodes that chose it (a tie keeps the node met first).
    # Otherwise a node made by a T-join (step 3), which is not snapped, could take the station
    # from the node lying on the station point itself.
    nearest: dict[Coord, tuple[int, float]] = {}
    matched: dict[int, Coord] = {}
    if cls_grid is not None:
        for n, d in g.nodes(data=True):
            j, dist = cls_grid.nearest(d["x"], d["y"], p.snap_tolerance_m)
            if j is not None:
                idx = kept[j]
                nearest[n] = (idx, dist)
                if idx not in matched or dist < nearest[matched[idx]][1]:
                    matched[idx] = n
    for n, d in g.nodes(data=True):
        d["kind"] = KIND_JUNCTION
        d["role"] = "transit"
        d["station_id"] = None
        d["name"] = ""
        d["snap_dist_m"] = None
        d["origin"] = ""
        d["absorbed"] = ""
        d["merged"] = ""
        idx, dist = nearest.get(n, (None, 0.0))
        if idx is not None and matched[idx] == n:
            s = stations[idx]
            d.update(
                kind=KIND_STATION,
                origin=ORIGIN_LAYER,
                station_id=s.id,
                name=s.name,
                snap_dist_m=round(dist, 2),
                role="source" if s.is_source else "transit",
                absorbed="; ".join(
                    f"{a['station_id']} {a['name']}".strip()
                    for a in report.absorbed
                    if a["source_id"] == s.id
                ),
            )
            continue
        deg = len(set(g.neighbors(n)))
        if deg > 1:
            near_edge = False
        elif area is not None:
            near_edge = area.distance(d["x"], d["y"]) <= p.boundary_tolerance_m
        else:
            near_edge = (
                d["x"] < xmin + mx or d["x"] > xmax - mx or d["y"] < ymin + my or d["y"] > ymax - my
            )
        if near_edge and deg <= 1:
            # a line was cut by the border of the study area (on the polygon; fallback: in the
            # margin strip), so the node stands for supply from outside.
            # Pass-through vertices (2 neighbours) are not taken: fake sources.
            d["kind"] = KIND_BOUNDARY
            d["role"] = "source" if p.boundary_as_source else "transit"
        elif deg <= 1:
            # dead end inside the area: a line ends where the stations layer has no point.
            # We treat it as a station without a name that does not supply anything;
            # the OSM check (osm_check.py) can later name it or mark it as a data gap.
            d["kind"] = KIND_STATION
            d["origin"] = ORIGIN_LINE_END
    report.n_stations_matched = len(matched)
    report.unmatched_station_ids = [
        s.id for i, s in enumerate(stations) if i not in matched and i not in owner
    ]

    # 6. contract degree-2 junctions: pylons and line joints
    for n in [n for n, d in g.nodes(data=True) if d["kind"] == KIND_JUNCTION]:
        if n not in g:
            continue
        nbrs = list(set(g.neighbors(n)))
        if len(nbrs) != 2 or g.degree(n) != 2:
            continue
        a, b = nbrs
        e1 = next(iter(g[n][a].values()))
        e2 = next(iter(g[n][b].values()))
        g.add_edge(
            a,
            b,
            line_ids=e1["line_ids"] + e2["line_ids"],
            parts=e1["parts"] + e2["parts"],
            length_m=e1["length_m"] + e2["length_m"],
            attrs=e1["attrs"],
        )
        g.remove_node(n)
        report.n_junctions_contracted += 1

    # 7. simple graph: parallel lines -> one connection (shortest length as weight)
    simple = nx.Graph()
    for n, d in g.nodes(data=True):
        simple.add_node(n, **d)
    for u, v, d in g.edges(data=True):
        if simple.has_edge(u, v):
            s = simple.edges[u, v]
            s["line_ids"] += d["line_ids"]
            s["parts"] += d["parts"]
            s["length_m_sum"] += d["length_m"]
            s["length_m"] = min(s["length_m"], d["length_m"])
            s["n_edges"] += 1
        else:
            simple.add_edge(
                u,
                v,
                line_ids=list(d["line_ids"]),
                parts=list(d["parts"]),
                length_m=d["length_m"],
                length_m_sum=d["length_m"],
                n_edges=1,
                attrs=d["attrs"],
            )
    for _, _, d in simple.edges(data=True):
        d["weight"] = max(d["length_m"], 1e-9)

    # 7b. junction merge: contract every connection not longer than the tolerance
    report.junction_merge_m = p.junction_merge_m
    if p.junction_merge_m is not None:
        simple = _merge_junctions(simple, p.junction_merge_m, report)

    # 7c. junctions with two neighbours left by step 6: 1 line going on as several
    #     parallel lines had degree 3+ in the multigraph and 2 after step 7. Contracted until
    #     nothing changes; after 7b, so the junction merge of the road profile sees the same graph
    report.n_junctions_contracted_simple = contract_chain_junctions(simple)

    # 9. components without any station: pieces of lines along the border
    #    (n, nodes, km) are dropped before the ids are given, so the ids stay dense
    (
        report.n_stationless_components,
        report.n_stationless_nodes,
        report.stationless_length_km,
    ) = drop_stationless_components(simple)

    # 8. relabel nodes from coordinate tuples to readable ids
    mapping: dict[Coord, str] = {}
    counters = {KIND_STATION: 0, KIND_BOUNDARY: 0, KIND_JUNCTION: 0}
    prefix = {KIND_STATION: "X", KIND_BOUNDARY: "B", KIND_JUNCTION: "J"}
    for n in sorted(simple.nodes, key=lambda c: (simple.nodes[c]["kind"], c)):
        kind = simple.nodes[n]["kind"]
        if kind == KIND_STATION and simple.nodes[n]["station_id"]:
            mapping[n] = str(simple.nodes[n]["station_id"])
        else:
            counters[kind] += 1
            mapping[n] = f"{prefix[kind]}{counters[kind]:04d}"
    simple = nx.relabel_nodes(simple, mapping)
    # which rule made the boundary nodes: the OSM check treats them accordingly
    simple.graph["boundary_rule"] = report.boundary_rule

    report.n_station_nodes = sum(1 for _, d in simple.nodes(data=True) if d["kind"] == KIND_STATION)
    report.n_boundary_nodes = sum(
        1 for _, d in simple.nodes(data=True) if d["kind"] == KIND_BOUNDARY
    )
    report.n_junction_nodes = sum(
        1 for _, d in simple.nodes(data=True) if d["kind"] == KIND_JUNCTION
    )
    unnamed = [d for _, d in simple.nodes(data=True) if d["origin"] == ORIGIN_LINE_END]
    report.n_unnamed_stations = len(unnamed)
    report.unnamed_station_coords = [(round(d["x"], 1), round(d["y"], 1)) for d in unnamed]
    report.n_edges = simple.number_of_edges()
    report.n_components = nx.number_connected_components(simple) if simple.number_of_nodes() else 0
    report.n_sources = sum(1 for _, d in simple.nodes(data=True) if d["role"] == "source")
    report.total_length_km = sum(d["length_m_sum"] for _, _, d in simple.edges(data=True)) / 1000.0
    return simple, report
