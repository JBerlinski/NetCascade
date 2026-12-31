"""The study area as a polygon: distance of a point to its boundary and point-in-area test.

Where it sits
-------------
``dock_widget._build`` reads the polygon layer chosen in "Granica obszaru (opcjonalnie)" (filled
in by itself when the lines file has a layer ``region``, written by
``scripts/fetch_osm_power.py``) with ``runner.read_area`` → rings in the project CRS →
``BuildParams.boundary`` → :class:`Area` in ``builder.build_network`` (step 5: a dead end on the
boundary is a boundary node). The OSM check (``osm_check.check_dead_ends``) uses the same rings
in WGS84 to tell whether an OSM line leaves the area (``runner.check_dead_ends_osm``).

Why
---
The lines of the raw OSM data were clipped to the voivodeship polygon, so a line cut by the
border ends exactly on that polygon (29 cut points, all within 0.03 m of the ``region`` layer).
A strip along the bounding rectangle of the data is not enough to find these points: a line ending
inside Świnoujście would be taken for supply from outside, and a line cut on a slanting part of the
border far from the rectangle would become an unnamed station.

Pure Python (no GIS library): rings are lists of (x, y); the boundary is cut into horizontal
bands, so a query looks only at the segments near the point. Tests: ``tests/test_builder.py``
(``test_area_*``, ``test_boundary_*``).
"""

from __future__ import annotations

import math
from collections import defaultdict

Coord = tuple[float, float]
Segment = tuple[float, float, float, float]


class Area:
    """A polygon given as rings (outer rings and holes, each without the closing vertex).

    ``distance(x, y)`` – metres (CRS units) to the nearest point of the boundary;
    ``contains(x, y)`` – even-odd rule over all rings (holes are outside).
    """

    def __init__(self, rings: list[list[Coord]], band: float | None = None) -> None:
        self.rings = [list(r) for r in rings if len(r) >= 3]
        self.segments: list[Segment] = [
            (a[0], a[1], b[0], b[1])
            for ring in self.rings
            for a, b in zip(ring, ring[1:] + ring[:1], strict=False)
        ]
        ys = [c[1] for r in self.rings for c in r] or [0.0]
        xs = [c[0] for r in self.rings for c in r] or [0.0]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))
        height = max(self.bbox[3] - self.bbox[1], 1e-9)
        self.band = band or max(height / 200.0, 1e-9)
        self.bands: dict[int, list[int]] = defaultdict(list)
        for i, (_x0, y0, _x1, y1) in enumerate(self.segments):
            for k in range(self._key(min(y0, y1)), self._key(max(y0, y1)) + 1):
                self.bands[k].append(i)

    def _key(self, y: float) -> int:
        return int(math.floor((y - self.bbox[1]) / self.band))

    def contains(self, x: float, y: float) -> bool:
        """Tell whether (x, y) lies inside the area (ray casting over the segments of its band)."""
        inside = False
        for i in self.bands.get(self._key(y), ()):
            ax, ay, bx, by = self.segments[i]
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
        return inside

    def distance(self, x: float, y: float) -> float:
        """Distance from (x, y) to the boundary (the nearest segment of any ring)."""
        best = math.inf
        k = self._key(y)
        r = 0
        while True:
            # bands k-r .. k+r cover every segment closer than r * band in y; stop once the
            # best distance found cannot be beaten by segments further away
            keys = (k - r, k + r) if r else (k,)
            for kk in keys:
                for i in self.bands.get(kk, ()):
                    best = min(best, _dist_to_segment(x, y, self.segments[i]))
            if best <= r * self.band or r > len(self.bands) + abs(k) + 1:
                return best
            r += 1


def _dist_to_segment(x: float, y: float, s: Segment) -> float:
    ax, ay, bx, by = s
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / seg2))
    return math.hypot(ax + t * dx - x, ay + t * dy - y)
