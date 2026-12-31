"""Network profiles: what a station and a line mean in OSM for each kind of network.

A profile only carries defaults and OSM tag filters. The graph model is the same
for every network; the profile tells the OSM check which objects to look
for around a dead end and which of them count as a source.

Chosen in the panel with the list "Rodzaj sieci" (``dock_widget.cb_profile``). Changing it:

* sets the default snapping tolerance and the "boundary nodes are sources" checkbox,
* sets the radius of the buffer around source plants (``source_buffer_m``, step 0 of the
  builder; ``None`` = off),
* sets the junction merge of the builder (``junction_merge_m``, step 7b: road 60 m –
  the smallest value that makes Rondo Daszyńskiego one node; power and other: off),
* enables/disables the OSM check button (``supports_osm_check``),
* sets the *flow* of the capacity model (between whom the routes run):
  ``power`` – from every source to every station (``sources_to_stations``),
  ``road`` – between all stations (``stations``), ``other`` – between all nodes
  (``all_pairs``, the original Motter–Lai model). The road and "other" choices are
  working assumptions.

| profile | stations in OSM | lines in OSM | source | snap |
|---|---|---|---|---|
| power | ``power=substation|plant`` | ``power=line|cable`` | ``power=plant`` ≥ 10 MW | 150 m |
| road | ``place=city|town|village`` | ``highway=motorway…secondary(_link)`` | ``place=city`` | 200 m |
| other | – (no OSM check) | – | – | 50 m |

The OSM check looks for the same objects the download scripts keep: lines
``power=line|cable`` (a high-voltage line turning into a ``minor_line`` is the end of the
network, not a gap) and roads ``motorway…secondary`` with their links (``fetch_osm_roads.py``,
no ``tertiary``). A plant is a source only from a minimum output (``plant:output:electricity``):
default ``MIN_SOURCE_PLANT_MW`` = 10 MW, the same default ``scripts/fetch_osm_power.py`` uses for
the role field (``--min-plant-mw``); in the panel the field "Minimalna moc elektrowni-źródła [MW]"
passes the value to the OSM check (``is_source(tags, min_plant_mw)``). A plant without
that tag counts as 0 MW in both places (not a source, logged).

Power: 150 m because the main data set is raw OSM – a line ends at the gate
of the substation while the station point is the centroid of its area. Buffer around source
plants: 0 m = the plant outline itself (sensitivity analysis); road and other: off.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

#: default minimum electrical output of a power plant that is a source of the power network – the
#: same default for the download script (role field) and for the OSM check (working
#: assumption); the panel field "Minimalna moc elektrowni-źródła [MW]" starts here
MIN_SOURCE_PLANT_MW = 10.0


@dataclass(frozen=True)
class NetworkProfile:
    """Defaults and OSM filters for one kind of critical-infrastructure network."""

    key: str
    #: Overpass tag filter for the lines of the network, e.g. ``["power"~"^(line|cable)$"]``
    osm_line_filter: str | None
    #: Overpass tag filter for station-like points/areas
    osm_station_filter: str | None
    #: tags of a station-like object (and the minimum plant output in MW) that make it a source
    is_source: Callable[[dict[str, str], float], bool]
    snap_tolerance_m: float = 50.0
    boundary_as_source: bool = True
    #: how far to look for a station-like object around a dead end
    check_radius_m: float = 300.0
    #: how far to look for a line continuing from the dead end (tight: a parallel line
    #: passing 100 m away must not count as a continuation)
    line_radius_m: float = 60.0
    #: capacity mode: between which nodes the flow runs (``cascade.FLOWS``)
    flow: str = "all_pairs"
    #: step 0 of the builder: objects and line ends within this distance of a source plant
    #: (outline, or point) belong to the plant node; ``None`` = off
    source_buffer_m: float | None = None
    #: step 7b of the builder: connections not longer than this are contracted (nodes of one
    #: complex intersection → one node); ``None`` = off
    junction_merge_m: float | None = None

    @property
    def supports_osm_check(self) -> bool:
        """Tell whether the OSM dead-end check can run (both OSM filters are set)."""
        return bool(self.osm_line_filter and self.osm_station_filter)


def plant_output_mw(tags: dict[str, str]) -> float | None:
    """Electrical output of a plant in MW from ``plant:output:electricity`` (None if missing).

    ``"908 MW"`` → 908, ``"1,2 GW"`` → 1200, ``"500 kW"`` → 0.5; a bare number is in watts
    (OSM convention). Also used by ``scripts/fetch_osm_power.py``.
    """
    raw = (tags.get("plant:output:electricity") or "").strip().lower().replace(",", ".")
    m = re.match(r"([\d.]+)\s*(gw|mw|kw|w)?", raw)
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    return val * {"gw": 1000.0, "mw": 1.0, "kw": 0.001, "w": 1e-6}[m.group(2) or "w"]


def _power_source(tags: dict[str, str], min_plant_mw: float = MIN_SOURCE_PLANT_MW) -> bool:
    """Tell whether OSM tags describe a source plant: ``power=plant`` with ≥ ``min_plant_mw``.

    Default 10 MW; the panel passes its field value.
    """
    return tags.get("power") == "plant" and (plant_output_mw(tags) or 0.0) >= min_plant_mw


def _road_source(tags: dict[str, str], min_plant_mw: float = MIN_SOURCE_PLANT_MW) -> bool:
    """Tell whether OSM tags describe a city (a source of the road network, working assumption).

    ``min_plant_mw`` is not used (roads have no plants); it keeps one signature for all profiles.
    """
    return tags.get("place") == "city"


PROFILES: dict[str, NetworkProfile] = {
    "power": NetworkProfile(
        key="power",
        osm_line_filter='["power"~"^(line|cable)$"]',  # as fetch_osm_power.py
        osm_station_filter='["power"~"^(substation|plant)$"]',
        is_source=_power_source,
        snap_tolerance_m=150.0,  # raw OSM: line ends at the gate, point at the centroid
        source_buffer_m=0.0,  # buffer = the plant outline itself
        boundary_as_source=True,
        flow="sources_to_stations",
    ),
    "road": NetworkProfile(
        key="road",
        osm_line_filter='["highway"~"^(motorway|trunk|primary|secondary)(_link)?$"]',
        osm_station_filter='["place"~"^(city|town|village)$"]',
        is_source=_road_source,
        snap_tolerance_m=200.0,
        junction_merge_m=60.0,  # smallest value making Rondo Daszyńskiego one node
        boundary_as_source=True,
        flow="stations",
    ),
    "other": NetworkProfile(
        key="other",
        osm_line_filter=None,
        osm_station_filter=None,
        is_source=lambda tags, min_plant_mw=MIN_SOURCE_PLANT_MW: False,
        snap_tolerance_m=50.0,
        boundary_as_source=True,
    ),
}
