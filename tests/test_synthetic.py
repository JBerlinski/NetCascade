"""Synthetic generator (``core/synthetic.py``): deterministic, and every injected feature is found by the builder.

Same seed → same network; the builder snaps the dirty ends, finds the boundary nodes, the
un-noded T-junction and the line ending in the middle of nowhere (unnamed station).

Run: ``uv run pytest`` (no QGIS needed; also in CI, job "lint + core tests").
"""

from netcascade.core.builder import BuildParams, build_network
from netcascade.core.synthetic import SyntheticParams, generate


def test_generate_is_deterministic_and_dirty_on_purpose():
    l1, s1 = generate(SyntheticParams(seed=7))
    l2, s2 = generate(SyntheticParams(seed=7))
    assert [ln.coords for ln in l1] == [ln.coords for ln in l2]
    assert [st.id for st in s1] == [st.id for st in s2]
    l3, _ = generate(SyntheticParams(seed=8))
    assert [ln.coords for ln in l3] != [ln.coords for ln in l1]

    g, rep = build_network(l1, s1, BuildParams())
    assert rep.n_stations_matched == len(s1) == 40
    assert rep.n_line_ends_snapped == 2  # two line ends stop short of their station
    assert rep.n_t_joins == 1  # un-noded T-junction
    assert rep.n_boundary_nodes == 3 and rep.n_unnamed_stations == 1
    assert rep.n_components == 1 and rep.n_sources == 3 + 3
