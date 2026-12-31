"""Random synthetic network for testing the plugin without real data.

Fully fictional, deterministic for a given seed, pure Python. The result is a
list of lines and a list of stations in a metric CRS (meant for EPSG:2180,
placed in central Poland so the map looks sensible). All numbers are working
assumptions, not a model of any real grid.

What the generator produces on purpose, so the builder has something to do:

- a connected backbone (minimum spanning tree over random station points) plus
  extra links for redundancy (``redundancy`` share of extra nearest-neighbour
  connections),
- ``n_plants`` stations marked as sources,
- ``n_boundary`` lines running from a station out past the edge of the area
  (external supply → boundary nodes),
- ``n_dirty`` line ends stopping a few metres short of their station (snapping),
- one line ending on the middle of another line (un-noded T-junction),
- one line stopping in the middle of nowhere (station missing from the layer).

Used by the button "Wygeneruj dane syntetyczne": ``runner.synthetic_layers``
turns the result into two memory layers (*Syntetyczne – stacje / linie*, field ``role``
= source for plants) and the panel selects them as input, so "Zbuduj sieć" can be clicked
right away. ``tests/test_synthetic.py`` checks that the builder finds every injected feature.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from netcascade.core.builder import LineInput, StationInput

#: lower-left corner of the synthetic area in EPSG:2180 (central Poland)
AREA_ORIGIN = (470_000.0, 450_000.0)


@dataclass(frozen=True)
class SyntheticParams:
    """Size and dirtiness of the generated network (working assumptions)."""

    seed: int = 1
    n_stations: int = 40
    n_plants: int = 3
    width_m: float = 120_000.0
    height_m: float = 90_000.0
    min_spacing_m: float = 6_000.0
    redundancy: float = 0.35
    n_boundary: int = 3
    n_dirty: int = 2


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _bend(a: tuple[float, float], b: tuple[float, float], rng: random.Random) -> list:
    """Draw a line from a to b with one or two gentle bends (looks like a real route)."""
    n = rng.choice((1, 1, 2))
    pts = [a]
    for k in range(1, n + 1):
        t = k / (n + 1)
        x, y = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
        off = _dist(a, b) * rng.uniform(-0.08, 0.08)
        dx, dy = -(b[1] - a[1]), b[0] - a[0]
        norm = math.hypot(dx, dy) or 1.0
        pts.append((x + off * dx / norm, y + off * dy / norm))
    pts.append(b)
    return pts


def generate(params: SyntheticParams | None = None) -> tuple[list[LineInput], list[StationInput]]:
    """Return (lines, stations) for the given parameters."""
    p = params or SyntheticParams()
    rng = random.Random(p.seed)
    ox, oy = AREA_ORIGIN

    # stations: random points with a minimum spacing
    pts: list[tuple[float, float]] = []
    tries = 0
    while len(pts) < p.n_stations and tries < 20_000:
        tries += 1
        c = (ox + rng.uniform(0, p.width_m), oy + rng.uniform(0, p.height_m))
        if all(_dist(c, q) >= p.min_spacing_m for q in pts):
            pts.append(c)
    n = len(pts)
    plants = set(rng.sample(range(n), min(p.n_plants, n)))
    stations = [
        StationInput(
            f"S{i + 1:03d}",
            x,
            y,
            name=f"Elektrownia {i + 1}" if i in plants else f"GPZ {i + 1}",
            is_source=i in plants,
            attrs={"power": "plant" if i in plants else "substation"},
        )
        for i, (x, y) in enumerate(pts)
    ]

    # backbone: minimum spanning tree (Prim)
    edges: set[tuple[int, int]] = set()
    in_tree = {0}
    while len(in_tree) < n:
        best = None
        for i in in_tree:
            for j in range(n):
                if j in in_tree:
                    continue
                d = _dist(pts[i], pts[j])
                if best is None or d < best[0]:
                    best = (d, i, j)
        _, i, j = best
        edges.add((min(i, j), max(i, j)))
        in_tree.add(j)

    # redundancy: extra links to the 2nd/3rd nearest neighbour
    n_extra = int(round(p.redundancy * n))
    candidates = []
    for i in range(n):
        near = sorted(range(n), key=lambda j: _dist(pts[i], pts[j]))[1:4]
        for j in near:
            e = (min(i, j), max(i, j))
            if e not in edges:
                candidates.append(e)
    rng.shuffle(candidates)
    for e in candidates:
        if n_extra <= 0:
            break
        if e not in edges:
            edges.add(e)
            n_extra -= 1

    lines: list[LineInput] = []
    for k, (i, j) in enumerate(sorted(edges)):
        lines.append(
            LineInput(
                f"L{k + 1:03d}",
                _bend(pts[i], pts[j], rng),
                {"voltage": rng.choice(("110000", "110000", "220000")), "power": "line"},
            )
        )

    # boundary lines: from stations nearest to the edge, out past the edge
    order = sorted(
        range(n),
        key=lambda i: min(
            pts[i][0] - ox, ox + p.width_m - pts[i][0], pts[i][1] - oy, oy + p.height_m - pts[i][1]
        ),
    )
    for i in order[: p.n_boundary]:
        x, y = pts[i]
        d = {
            "w": x - ox,
            "e": ox + p.width_m - x,
            "s": y - oy,
            "n": oy + p.height_m - y,
        }
        side = min(d, key=d.get)
        out = {
            "w": (ox - 0.04 * p.width_m, y),
            "e": (ox + 1.04 * p.width_m, y),
            "s": (x, oy - 0.04 * p.height_m),
            "n": (x, oy + 1.04 * p.height_m),
        }[side]
        lines.append(
            LineInput(f"L{len(lines) + 1:03d}", _bend((x, y), out, rng), {"power": "line"})
        )

    # dirty: line ends stopping short of their station
    for ln in rng.sample(lines[: len(edges)], min(p.n_dirty, len(edges))):
        a, b = ln.coords[0], ln.coords[1]
        d = _dist(a, b) or 1.0
        gap = rng.uniform(5.0, 25.0)
        ln.coords[0] = (a[0] + (b[0] - a[0]) * gap / d, a[1] + (b[1] - a[1]) * gap / d)
    # un-noded T-junction: a new line from a station to the middle of a long line
    long = max(lines[: len(edges)], key=lambda ln: _dist(ln.coords[0], ln.coords[-1]))
    mid_a, mid_b = long.coords[0], long.coords[1]
    mid = ((mid_a[0] + mid_b[0]) / 2, (mid_a[1] + mid_b[1]) / 2)
    far = max(range(n), key=lambda i: _dist(pts[i], mid) if _dist(pts[i], mid) < 40_000 else 0)
    lines.append(LineInput(f"L{len(lines) + 1:03d}", _bend(pts[far], mid, rng), {"power": "line"}))
    # a line that stops in the middle of nowhere (station missing from the layer)
    i = order[-1]
    x, y = pts[i]
    ang = rng.uniform(0, 2 * math.pi)
    end = (x + 9_000 * math.cos(ang), y + 9_000 * math.sin(ang))
    lines.append(LineInput(f"L{len(lines) + 1:03d}", _bend((x, y), end, rng), {"power": "line"}))
    return lines, stations
