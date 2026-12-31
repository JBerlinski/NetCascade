"""Step 1b (button "Sprawdź końce linii w OSM"): check the dead ends of the network in OpenStreetMap.

Where it sits
-------------
``dock_widget._check_osm`` → ``runner.check_dead_ends_osm`` (converts graph coordinates to
WGS84 lat/lon and computes the data extent) → :func:`check_dead_ends` (this module, asks
Overpass) → :func:`apply_checks` (changes the graph in place) → the panel recomputes the
reference betweenness and closeness (``runner.annotate_centrality``) and redraws the network
layers. Only the ``power`` and ``road`` profiles have OSM filters (``profiles.py``); ``other``
skips OSM entirely.

Why
---
The builder cannot know what is behind a dead end: a station missing from the stations
layer, a line that leaves the study area, or a line missing from the input. Each answer
changes the result of a failure (a source or not, connected or not), so it is checked, not
guessed, and the conclusion is written into the graph.

Verdicts
--------
For every boundary node and every unnamed station (a line ending inside the area)
the check looks, within ``radius_m``:

1. in the graph itself: is there a named station close by (the line end was just
   outside the snapping tolerance)?
   → the dead end is joined to that station (its connection is re-attached);
2. in OSM: is there a station-like object (substation, plant / city) → the dead end
   is that station;
3. a dead end at the edge of the data (boundary candidate) with no station, or any
   dead end where an OSM line leaves the study area → boundary node: the line was
   cut by the border of the study area and the node stands for supply from the
   neighbour. "Leaves" is measured against the area polygon (layer ``region``),
   or, without one, against the bounding rectangle of the data;
4. in OSM, within the tight ``line_radius_m``: a line runs on through the point, or
   a second line segment starts where ours ends → the connection continues in OSM
   but is missing from the input: the point becomes a plain junction of the line;
5. otherwise: nothing continues, the line really ends here: a station without a name.

The order above is the priority: a graph station nearby wins over an OSM station, which
wins over "boundary", then "gap", then "end". A boundary candidate stays a boundary node even
when OSM shows nothing around it: the line was cut by the extent of the data.

Boundary nodes made from the area polygon (``graph.graph["boundary_rule"] == "area"``)
lie exactly where the download script cut a line at the border, so the line does go on outside
the area: they always get the verdict ``boundary``, before ``near_station`` and ``station``. A
station within 300 m of such a point is either outside the area (where the line goes – supply
from the neighbour) or inside it (the line leaves that station and crosses the border nearby);
joining or naming the point would cut the link to the outside. The OSM answer is still read and
reported (``line_leaves_extent``; the panel log names boundary nodes for which OSM no longer
shows a line leaving the area – the map changed since the download).

Radii come from the profile: ``check_radius_m`` (300 m) for stations, ``line_radius_m``
(60 m) for lines, so a parallel line 100 m away does not count as a continuation. Points are
sent in batches of 40 per Overpass query; mirrors are tried in turn (``OVERPASS_URLS``). If
OSM cannot be reached the verdict is ``unknown`` (or ``near_station`` from the local check)
and the error is reported, not raised.

The conclusions are written straight into the graph (``apply_checks``); there is
no separate diagnostic layer. The verdict stays in the node attribute ``osm_check``
(visible in *Sieć – węzły*); an OSM station also gets ``osm_ref`` (e.g. ``way/123``).

OSM data © OpenStreetMap contributors, ODbL. Pure Python (urllib); the fetch can
be replaced for tests.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import re
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import networkx as nx

from netcascade.core.area import Area
from netcascade.core.builder import (
    KIND_BOUNDARY,
    KIND_JUNCTION,
    KIND_STATION,
    ORIGIN_LINE_END,
    contract_chain_junctions,
    drop_stationless_components,
)
from netcascade.core.osm_cache import OsmCache, now_utc, point_key
from netcascade.core.profiles import MIN_SOURCE_PLANT_MW, NetworkProfile, plant_output_mw

logger = logging.getLogger("NetCascade.osm_check")

OVERPASS_URLS = [
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass-api.de/api/interpreter",
]
ORIGIN_OSM = "osm"

VERDICT_NEAR_STATION = "near_station"  # a graph station is within the radius: joined to it
VERDICT_STATION = "station"  # OSM has a station here: name it
VERDICT_BOUNDARY = "boundary"  # an OSM line leaves the data extent: real boundary
VERDICT_GAP = "gap"  # another OSM line continues: data gap
VERDICT_END = "end"  # nothing continues in OSM: real end of the network
VERDICT_UNKNOWN = "unknown"  # OSM not reachable

LatLon = tuple[float, float]
Fetch = Callable[[str], list[dict[str, Any]]]


@dataclass
class EndCheck:
    """Result of the check for one dead end."""

    node_id: str
    kind_before: str
    lat: float
    lon: float
    verdict: str = VERDICT_UNKNOWN
    osm_name: str = ""
    osm_type: str = ""
    osm_dist_m: float | None = None
    osm_is_source: bool = False
    #: OSM station is a ``power=plant``: its output in MW (None = no ``plant:output:electricity``)
    osm_is_plant: bool = False
    osm_plant_mw: float | None = None
    near_station_id: str = ""
    near_station_name: str = ""
    near_station_dist_m: float | None = None
    osm_ref: str = ""
    n_osm_lines: int = 0
    line_leaves_extent: bool = False
    #: the node lies on the border of the area polygon (builder rule ``area``)
    on_area_boundary: bool = False
    #: the answers came from the disk cache (``osm_cache.OsmCache``), not from Overpass
    from_cache: bool = False
    error: str = ""


@dataclass
class CheckSummary:
    """All checks of one run plus the fetch error, if any."""

    checks: list[EndCheck] = field(default_factory=list)
    n_queried: int = 0
    n_merged: int = 0
    error: str = ""
    #: minimum plant output [MW] used for ``osm_is_source`` in this run (panel field)
    min_plant_mw: float = MIN_SOURCE_PLANT_MW
    #: "leaves the area" measured against the area polygon (``area``) or the data rectangle
    #: (``extent``)
    leaves_rule: str = "extent"
    #: answers taken from the disk cache and the dates (YYYY-MM-DD) of those answers
    n_from_cache: int = 0
    cache_dates: set[str] = field(default_factory=set)
    #: the user stopped the check before every point was asked (background task)
    cancelled: bool = False
    #: (server, date of its OSM data) of the live answers of this run
    servers: set[tuple[str, str]] = field(default_factory=set)
    #: step 9 of the builder after the verdicts: components without any station dropped
    n_stationless_components: int = 0
    n_stationless_nodes: int = 0
    stationless_length_km: float = 0.0
    #: step 7c of the builder after the verdicts: junctions with two neighbours removed
    n_junctions_contracted: int = 0
    #: ``near_station`` to a station the dead end was already connected to: that connection
    #: would be a loop inside the station and is dropped (connections, distinct lines, km)
    n_station_loops: int = 0
    n_station_loop_lines: int = 0
    station_loops_km: float = 0.0

    def count(self, verdict: str) -> int:
        return sum(1 for c in self.checks if c.verdict == verdict)


def _dist_m(a: LatLon, b: LatLon) -> float:
    """Equirectangular distance in metres (fine for a few hundred metres)."""
    dy = (b[0] - a[0]) * 110_574.0
    dx = (b[1] - a[1]) * 111_320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(dx, dy)


def _dist_to_polyline_m(here: LatLon, pts: list[LatLon]) -> float:
    """Distance in metres from ``here`` to the nearest point of a polyline (segments, not vertices)."""
    if len(pts) == 1:
        return _dist_m(here, pts[0])
    k = 111_320.0 * math.cos(math.radians(here[0]))

    def xy(p: LatLon) -> tuple[float, float]:
        return (p[1] - here[1]) * k, (p[0] - here[0]) * 110_574.0

    best = math.inf
    for a, b in zip(pts, pts[1:], strict=False):
        ax, ay = xy(a)
        bx, by = xy(b)
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def overpass_fetch(
    query: str,
    timeout: int = 120,
    answer: dict[str, str] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """Run one Overpass query, trying the mirrors in turn.

    ``answer`` gets the mirror that answered (``server``) and the date of its OSM data
    (``osm_base``), stored with the answers in the cache. ``cancelled()`` true = the check was
    stopped ("Przerwij"): no further mirror is tried and nothing is logged.
    """
    last = ""
    for url in OVERPASS_URLS:
        if cancelled is not None and cancelled():
            raise RuntimeError("OSM check cancelled")
        try:
            req = urllib.request.Request(
                url,
                data=("data=" + urllib.parse.quote(query)).encode(),
                headers={"User-Agent": "NetCascade (QGIS plugin, student thesis)", "Accept": "*/*"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.load(resp)
            # who answered and how fresh its copy of OSM is (a mirror can lag months)
            if answer is not None:
                answer["server"] = url
                answer["osm_base"] = data.get("osm3s", {}).get("timestamp_osm_base", "")
            return list(data.get("elements", []))
        except Exception as exc:  # noqa: BLE001
            last = f"{url}: {exc}"
            if cancelled is None or not cancelled():
                logger.warning("Overpass failed: %s", last)
    raise RuntimeError(last or "no Overpass mirror configured")


def build_query(points: list[LatLon], profile: NetworkProfile, radius_m: float) -> str:
    """Return one Overpass QL query: station-like objects and lines around every point.

    ``out tags geom`` returns full geometries, so distances to lines can be measured to the
    segments, not only to the vertices.
    """
    parts = []
    for lat, lon in points:
        around = f"(around:{radius_m:.0f},{lat:.6f},{lon:.6f})"
        parts.append(f"nwr{around}{profile.osm_station_filter};")
        parts.append(f"way{around}{profile.osm_line_filter};")
    return f"[out:json][timeout:120];({''.join(parts)});out tags geom;"


def _element_points(e: dict[str, Any]) -> list[LatLon]:
    """Return the (lat, lon) vertices of an Overpass element (node, way or relation)."""
    if e.get("type") == "node":
        return [(e["lat"], e["lon"])]
    if e.get("type") == "relation":  # substations mapped as multipolygons
        pts = []
        for m in e.get("members", []):
            if "lat" in m:
                pts.append((m["lat"], m["lon"]))
            pts += [(g["lat"], g["lon"]) for g in m.get("geometry", []) if g]
        return pts
    return [(g["lat"], g["lon"]) for g in e.get("geometry", [])]


def _is_line(e: dict[str, Any], profile: NetworkProfile) -> bool:
    """Tell whether an OSM way matches the line filter of the profile (``["key"~"regex"]``).

    The Overpass query already uses that filter; checking it again here keeps answers saved
    with an older, wider filter (e.g. with ``minor_line``) from counting when replayed.
    """
    m = re.fullmatch(r'\["([^"]+)"~"([^"]+)"\]', profile.osm_line_filter or "")
    if m is None:
        return e.get("type") == "way"
    value = e.get("tags", {}).get(m.group(1))
    return e.get("type") == "way" and value is not None and re.search(m.group(2), value) is not None


def _is_station(e: dict[str, Any], profile: NetworkProfile) -> bool:
    """Tell whether an OSM element is station-like: substation/plant (power) or a place (road)."""
    tags = e.get("tags", {})
    if profile.key == "power":
        return tags.get("power") in ("substation", "plant")
    if profile.key == "road":
        return "place" in tags
    return False


def dead_ends(graph: nx.Graph) -> list[str]:
    """Node ids to check: boundary nodes and stations that came from a line end."""
    return [
        n
        for n, d in graph.nodes(data=True)
        if d["kind"] == KIND_BOUNDARY
        or (d["kind"] == KIND_STATION and d.get("origin") == ORIGIN_LINE_END)
    ]


def check_dead_ends(
    graph: nx.Graph,
    to_latlon: Callable[[float, float], LatLon],
    extent_latlon: tuple[float, float, float, float],
    profile: NetworkProfile,
    radius_m: float | None = None,
    fetch: Fetch | None = None,
    batch: int = 40,
    min_plant_mw: float = MIN_SOURCE_PLANT_MW,
    area_latlon: list[list[LatLon]] | None = None,
    cache: OsmCache | None = None,
    refresh: bool = False,
    progress: Callable[[float], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    source: str = "",
) -> CheckSummary:
    """Check every dead end of ``graph`` (see module docstring). The graph is not changed here.

    Args:
        graph: The built network.
        to_latlon: Converts graph coordinates (metric CRS) to (lat, lon)
        extent_latlon: (min_lat, min_lon, max_lat, max_lon) of the input data
        profile: Network profile: what counts as a station, a line and a source in OSM.
        radius_m: Search radius around a dead end [m]; ``None`` = the value of the profile.
        fetch: Function running one Overpass query; tests pass a fake one (offline)
        batch: Number of dead ends asked in one query.
        min_plant_mw: A ``power=plant`` found in OSM is a source from this output on (panel field
            "Minimalna moc elektrowni-źródła [MW]", default 10 MW)
        area_latlon: Rings of the study area polygon as (lat, lon) (layer ``region``): an OSM line
            with a vertex outside it leaves the area. ``None`` = the rectangle ``extent_latlon``
        cache: Disk cache of the answers (``osm_cache.OsmCache``): a dead end found in it is
            judged from it (``EndCheck.from_cache``), the others are asked live and stored with the
            server that answered (``source`` when the fetch does not say)
        refresh: Ask every point live, also the ones found in ``cache``.
        source: Name of the server stored with an answer when the fetch does not say it.
        progress: For the background task of the panel (``runner.OsmCheckTask``): called as
            ``progress(share)`` before every query.
        cancelled: ``cancelled()`` true = stop before the next query (``summary.cancelled``).
            An answer that comes after ``cancelled()`` turned true is dropped: not judged, not cached
            ("Przerwij" does not wait for it)
    """
    radius = radius_m if radius_m is not None else profile.check_radius_m
    line_radius = min(radius, profile.line_radius_m)
    #: who answered the last query of *this* check (filled by ``overpass_fetch``): per check, so a
    #: check abandoned in the background cannot mix its server into the next one
    answer: dict[str, str] = {}
    if fetch is None:
        fetch = functools.partial(overpass_fetch, answer=answer, cancelled=cancelled)
    summary = CheckSummary(min_plant_mw=min_plant_mw)
    # the area as (x, y) = (lon, lat): containment needs no metric CRS
    area = (
        Area([[(lon, lat) for lat, lon in ring] for ring in area_latlon]) if area_latlon else None
    )
    summary.leaves_rule = "area" if area is not None else "extent"
    on_border = graph.graph.get("boundary_rule") == "area"
    ids = dead_ends(graph)
    if not ids:
        return summary
    checks = []
    for n in ids:
        d = graph.nodes[n]
        lat, lon = to_latlon(d["x"], d["y"])
        checks.append(
            EndCheck(
                node_id=n,
                kind_before=d["kind"],
                lat=lat,
                lon=lon,
                on_area_boundary=on_border and d["kind"] == KIND_BOUNDARY,
            )
        )
    # 1. local check: a named graph station within the radius (snapping tolerance too small)
    named = [
        (n, d)
        for n, d in graph.nodes(data=True)
        if d["kind"] == KIND_STATION and d.get("origin") != ORIGIN_LINE_END
    ]
    for c in checks:
        x, y = graph.nodes[c.node_id]["x"], graph.nodes[c.node_id]["y"]
        best = None
        for n, d in named:
            dist = math.hypot(d["x"] - x, d["y"] - y)
            if dist <= radius and (best is None or dist < best[1]):
                best = (n, dist)
        if best is not None:
            c.near_station_id = best[0]
            c.near_station_name = graph.nodes[best[0]].get("name") or best[0]
            c.near_station_dist_m = round(best[1], 1)
    if not profile.supports_osm_check:
        for c in checks:
            c.verdict = VERDICT_NEAR_STATION if c.near_station_id else VERDICT_UNKNOWN
            if c.on_area_boundary:
                c.verdict = VERDICT_BOUNDARY
        summary.checks = checks
        return summary
    # 2. OSM: answers from the disk cache where known, the rest asked live in batches
    min_lat, min_lon, max_lat, max_lon = extent_latlon

    def leaves_area(pts: list[LatLon]) -> bool:
        if area is not None:
            return any(not area.contains(p[1], p[0]) for p in pts)
        return any(
            p[0] < min_lat or p[0] > max_lat or p[1] < min_lon or p[1] > max_lon for p in pts
        )

    def judge(c: EndCheck, elements: list[dict[str, Any]]) -> None:
        _judge(c, elements, profile, radius, line_radius, min_plant_mw, leaves_area)

    def key(c: EndCheck) -> str:
        return point_key(profile.key, radius, line_radius, c.lat, c.lon)

    todo = []
    for c in checks:
        entry = None if (cache is None or refresh) else cache.get(key(c))
        if entry is None:
            todo.append(c)
            continue
        c.from_cache = True
        summary.n_from_cache += 1
        summary.cache_dates.add(str(entry.get("queried_utc", ""))[:10])
        judge(c, entry["elements"])
    for i in range(0, len(todo), batch):
        if cancelled is not None and cancelled():
            summary.cancelled = True
            break
        if progress is not None:
            progress(i / len(todo))
        chunk = todo[i : i + batch]
        answer.clear()
        failure = None
        try:
            elements = fetch(build_query([(c.lat, c.lon) for c in chunk], profile, radius))
        except Exception as exc:  # noqa: BLE001
            failure = exc
        if cancelled is not None and cancelled():
            # "Przerwij" came while Overpass was answering: the answer is dropped
            summary.cancelled = True
            break
        if failure is not None:
            summary.error = str(failure)
            for c in chunk:
                c.error = str(failure)
                c.verdict = VERDICT_NEAR_STATION if c.near_station_id else VERDICT_UNKNOWN
                if c.on_area_boundary:
                    c.verdict = VERDICT_BOUNDARY  # known without OSM
            continue
        summary.n_queried += len(chunk)
        queried = now_utc()
        server = answer.get("server") or source or "Overpass"
        osm_base = answer.get("osm_base", "")
        summary.servers.add((server, osm_base))
        for c in chunk:
            # one query covers the whole batch: keep only the elements close to *this* point
            near = [
                e
                for e in elements
                if (pts := _element_points(e))
                and _dist_to_polyline_m((c.lat, c.lon), pts) <= radius
            ]
            judge(c, near)
            if cache is not None:
                cache.put(key(c), near, server, queried, osm_base)
        if cache is not None:
            cache.save()  # after every query: an interrupted check keeps what it got
    if progress is not None:
        progress(1.0)
    summary.checks = checks
    return summary


def _judge(
    c: EndCheck,
    elements: list[dict[str, Any]],
    profile: NetworkProfile,
    radius: float,
    line_radius: float,
    min_plant_mw: float,
    leaves_area: Callable[[list[LatLon]], bool],
) -> None:
    """Give one dead end its verdict from the OSM elements around it (module docstring, 1-5)."""
    here = (c.lat, c.lon)
    best_station = None
    lines_here = 0
    n_ending = 0
    passes_through = False
    leaves = False
    for e in elements:
        pts = _element_points(e)
        if not pts:
            continue
        dist = _dist_to_polyline_m(here, pts)
        if dist > radius:
            continue
        if _is_station(e, profile):
            if best_station is None or dist < best_station[1]:
                best_station = (e, dist)
        elif _is_line(e, profile) and dist <= line_radius:
            lines_here += 1
            ends_in = sum(1 for q in (pts[0], pts[-1]) if _dist_m(here, q) <= line_radius)
            if ends_in == 0:
                passes_through = True  # the OSM line runs on through this point
            else:
                n_ending += 1  # an OSM line (segment) starts or ends here
            leaves = leaves or leaves_area(pts)
    c.n_osm_lines = lines_here
    c.line_leaves_extent = leaves
    # the connection continues in OSM when a line runs through the point, or when a second
    # line (segment) starts where ours ends
    continues = passes_through or n_ending >= 2
    if best_station is not None:
        e, dist = best_station
        tags = e.get("tags", {})
        c.osm_ref = f"{e['type']}/{e['id']}"
        c.osm_name = tags.get("name") or tags.get("ref") or ""
        c.osm_type = next((f"{k}={tags[k]}" for k in ("power", "place") if k in tags), "")
        c.osm_dist_m = round(dist, 1)
        c.osm_is_source = profile.is_source(tags, min_plant_mw)
        c.osm_is_plant = tags.get("power") == "plant"
        c.osm_plant_mw = plant_output_mw(tags) if c.osm_is_plant else None
    if c.on_area_boundary:
        # a cut point of the line at the border: the line goes on outside
        c.verdict = VERDICT_BOUNDARY
    elif c.near_station_id:
        c.verdict = VERDICT_NEAR_STATION
    elif best_station is not None:
        c.verdict = VERDICT_STATION
    elif c.kind_before == KIND_BOUNDARY or leaves:
        # at the edge of the data with no station: the line was cut by the border of the study
        # area, so the node stands for supply from the neighbour
        c.verdict = VERDICT_BOUNDARY
    elif continues:
        c.verdict = VERDICT_GAP
    else:
        c.verdict = VERDICT_END


def merge_into_station(graph: nx.Graph, node: str, station: str) -> tuple[int, int, float]:
    """Re-attach the connections of a dead end to a nearby station and drop the dead end.

    The line geometry is kept as it is (the gap between the line end and the station
    stays visible on the map); only the graph topology changes. A connection between the dead
    end and that very station would become a loop inside the station: it is dropped, like a
    line with both ends in one station in step 4 of the builder. Returns what was dropped as
    such loops: (connections, lines, km) – reported in the log (before, silently).
    """
    loops = lines = 0
    km = 0.0
    for nbr in list(graph.neighbors(node)):
        if nbr == station:
            d = graph.edges[node, nbr]
            loops += 1
            lines += len(set(d.get("line_ids", [])))
            km += d.get("length_m_sum", 0.0) / 1000.0
            continue
        d = graph.edges[node, nbr]
        if graph.has_edge(station, nbr):
            s = graph.edges[station, nbr]
            s["line_ids"] = list(s["line_ids"]) + list(d["line_ids"])
            s["parts"] = list(s["parts"]) + list(d["parts"])
            s["length_m_sum"] += d["length_m_sum"]
            s["length_m"] = min(s["length_m"], d["length_m"])
            s["n_edges"] += d["n_edges"]
            s["weight"] = max(s["length_m"], 1e-9)
        else:
            graph.add_edge(
                station, nbr, **{k: (list(v) if isinstance(v, list) else v) for k, v in d.items()}
            )
    graph.remove_node(node)
    return loops, lines, km


def apply_checks(graph: nx.Graph, summary: CheckSummary, boundary_as_source: bool) -> int:
    """Reclassify the checked nodes in place. Returns the number of nodes changed.

    ``near_station`` → the dead end is merged into that station (``summary.n_merged``; its
    connection to that very station is dropped as a loop – ``summary.n_station_loops``,
    ``n_station_loop_lines``, ``station_loops_km``);
    ``station`` → station named from OSM (``origin = osm``; a source if OSM says plant/city);
    ``boundary`` → boundary node (a source when ``boundary_as_source``); ``gap`` → plain
    junction (the line continues in OSM); ``end`` → unnamed station; ``unknown`` → unchanged.
    Then junctions left with two neighbours are contracted (step 7c of the builder;
    ``summary.n_junctions_contracted``) and components without any station are dropped (step 9
    of the builder; counted in ``summary.n_stationless_*``). This is an explicit change
    requested by the user with the button, logged in the panel.
    """
    changed = 0
    for c in summary.checks:
        if c.node_id not in graph:
            continue
        d = graph.nodes[c.node_id]
        before = (d["kind"], d["role"], d.get("name", ""))
        d["osm_check"] = c.verdict
        if c.verdict == VERDICT_NEAR_STATION and c.near_station_id in graph:
            loops, lines, km = merge_into_station(graph, c.node_id, c.near_station_id)
            summary.n_station_loops += loops
            summary.n_station_loop_lines += lines
            summary.station_loops_km += km
            graph.nodes[c.near_station_id]["osm_check"] = VERDICT_NEAR_STATION
            summary.n_merged += 1
            changed += 1
            continue
        if c.verdict == VERDICT_STATION:
            d["kind"] = KIND_STATION
            d["origin"] = ORIGIN_OSM
            d["name"] = c.osm_name
            d["osm_ref"] = c.osm_ref
            d["role"] = "source" if c.osm_is_source else "transit"
        elif c.verdict == VERDICT_BOUNDARY:
            d["kind"] = KIND_BOUNDARY
            d["role"] = "source" if boundary_as_source else "transit"
        elif c.verdict == VERDICT_GAP:
            # the line continues in OSM: the point is just a branch of the line, not a station
            d["kind"] = KIND_JUNCTION
            d["origin"] = ORIGIN_LINE_END
            d["role"] = "transit"
        elif c.verdict == VERDICT_END:
            # nothing continues: a station without a name that supplies nothing
            d["kind"] = KIND_STATION
            d["origin"] = ORIGIN_LINE_END
            d["role"] = "transit"
        if (d["kind"], d["role"], d.get("name", "")) != before:
            changed += 1
    # the verdicts change degrees (near_station re-attaches connections, gap turns a dead end
    # into a junction): junctions left with two neighbours are contracted (step 7c)
    summary.n_junctions_contracted = contract_chain_junctions(graph)
    (
        summary.n_stationless_components,
        summary.n_stationless_nodes,
        summary.stationless_length_km,
    ) = drop_stationless_components(graph)
    return changed
