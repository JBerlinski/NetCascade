"""Charts of the window "NetCascade – skutki awarii" (``netcascade/charts.py``).

A square fed from a source (as in ``test_core.SQUARE``): the failure of ``a`` switches off its
two connections (wave 0), at α = 0 the two connections of the other route are overloaded and
switched off in wave 1, so ``b`` and ``c`` are cut. Checked on every chart:

* the title by the pattern "<what>: awaria <stations> (<model>, α = …, <mode>)" – α and
  "wyłączanie" / "degradacja" only in the capacity model, "Stacja elektroenergetyczna" and quotes dropped;
* nothing on the chart but data, axes, bar values and a legend (no components, S, cut names,
  waves / stop / E/E₀);
* nothing cut off – every text inside the figure, the legend inside the plot area – at the size
  of the saved file and at the size of the window;
* hatching, not only colour (grayscale print);
* waves: two panels with one wave axis, wave 0 with its own hatching, no legend; ``degrade``
  counts the connections lengthened in a wave;
* betweenness without any station that gains: a centred message, no axes;
* full station names on the axis; the warning when the supply rule is off;
* export "bez tytułów": no chart title nor suptitle, the panel titles of the waves and
  the supply note stay, nothing cut and no empty strip where the title was; the list of charts
  (``chart_items``) in the order of the tabs and the ZIP with PNG 300 dpi + SVG of each.

Run: ``uv run pytest`` (no QGIS needed; also in CI, job "lint + core tests").
"""

import re
import zipfile
from types import SimpleNamespace

import networkx as nx
import pytest

pytest.importorskip("matplotlib")
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from netcascade import charts  # noqa: E402
from netcascade.core.cascade import (  # noqa: E402
    FLOW_SOURCES_TO_STATIONS,
    MODE_CAPACITY,
    MODE_TOPOLOGICAL,
    OVERLOAD_DEGRADE,
    Scenario,
    run_cascade,
)

MORZYCZYN = 'Stacja elektroenergetyczna "Morzyczyn" 400/220/110 kV'
LONG = "Stacja elektroenergetyczna 110/15 kV Bardzo Długa Nazwa Stacji Przemysłowej Północ"
#: the chart window (820 x 540 dialog) shows a figure of about 8.0 x 4.8 in at 100 dpi
WINDOW = (8.0, 4.8)
NUMBER = re.compile(r"^\d[\d ]*$")


def _square():
    g = nx.Graph()
    names = {"S": "Elektrownia S", "a": MORZYCZYN, "b": LONG, "c": "„Gryfino” 110 kV"}
    for i, (n, name) in enumerate(names.items()):
        g.add_node(
            n,
            x=float(i),
            y=0.0,
            role="source" if n == "S" else "transit",
            name=name,
            kind="station",
            bc=0.1 * i,
            closeness=0.01 * (i + 1),
        )
    for u, v in [("S", "a"), ("a", "b"), ("S", "c"), ("c", "b")]:
        g.add_edge(u, v, length_m=1000.0, length_m_sum=1000.0, weight=1000.0)
    return g


def _run(g, **kw):
    sc = dict(mode=MODE_CAPACITY, alpha=0.0, flow=FLOW_SOURCES_TO_STATIONS)
    sc.update(kw)
    return run_cascade(g, Scenario(initial_nodes=["a"], **sc))


def _title(ax_or_fig):
    """Title as one line (the chart breaks it after the colon); a figure: its suptitle."""
    if hasattr(ax_or_fig, "get_title"):
        t = ax_or_fig.get_title()
    else:  # Figure.get_suptitle only from matplotlib 3.8
        t = ax_or_fig._suptitle.get_text()
    return t.replace("\n", " ")


def _assert_nothing_cut(fig, size=None):
    """Everything drawn lies inside the figure; every legend inside its plot area."""
    FigureCanvasAgg(fig)
    if size:
        fig.set_size_inches(*size)
    fig.canvas.draw()
    r = fig.canvas.get_renderer()
    w, h = fig.get_size_inches()
    tight = fig.get_tightbbox(r)  # inches; only the artists that are drawn
    assert tight.x0 >= -0.01 and tight.y0 >= -0.01, tight
    assert tight.x1 <= w + 0.01 and tight.y1 <= h + 0.01, tight
    for ax in fig.axes:
        leg = ax.get_legend()
        if leg is not None:
            lb, ab = leg.get_window_extent(r), ax.bbox
            assert ab.x0 <= lb.x0 and lb.x1 <= ab.x1 and ab.y0 <= lb.y0 and lb.y1 <= ab.y1


def _assert_no_gap_on_top(fig, size=None):
    """The highest thing drawn (title, note, panel title or the plot) touches the top margin.

    Catches the empty strip a title leaves when it is dropped but its room is not.
    Figures with only a centred message (axes off) are skipped.
    """
    FigureCanvasAgg(fig)
    if size:
        fig.set_size_inches(*size)
    fig.canvas.draw()
    r = fig.canvas.get_renderer()
    if not any(ax.axison for ax in fig.axes):
        return
    tops = []
    if fig._suptitle is not None and fig._suptitle.get_text().strip():
        tops.append(fig._suptitle.get_window_extent(r).y1)
    for ax in fig.axes:
        tops.append(ax.bbox.y1)
        for t in [ax.title, ax._left_title, *ax.texts]:
            if t.get_text().strip():
                tops.append(t.get_window_extent(r).y1)
    gap = (fig.bbox.y1 - max(tops)) / fig.dpi
    assert gap <= 0.15, f"{gap:.2f} in of empty space above the chart"


def _all_charts(g, res, after, titles):
    """Every chart of the window for one run (summary, waves, betweenness, closeness)."""
    return [it.make(titles) for it in charts.chart_items(g, res, after)]


def _texts(ax):
    return [t.get_text() for t in ax.texts]


def test_title_pattern_model_and_names():
    g = _square()
    topo = run_cascade(g, Scenario(MODE_TOPOLOGICAL, ["a"]))
    assert charts.chart_title(g, topo, "Liczba stacji według stanu po awarii") == (
        "Liczba stacji według stanu po awarii: awaria Morzyczyn 400/220/110 kV (topologiczny)"
    )
    cap = _run(g, alpha=0.2)
    assert charts.chart_title(g, cap, "X").endswith("(pojemnościowy, α = 0,2, wyłączanie)")
    many = run_cascade(g, Scenario(MODE_TOPOLOGICAL, ["S", "a", "b", "c"]))
    assert charts.failure_names(g, many).endswith("(+1)")
    assert '"' not in charts.failure_names(g, many) and "Stacja" not in charts.failure_names(
        g, many
    )


def test_summary_chart_shows_only_the_bars():
    g = _square()
    res = _run(g)
    fig = charts.chart_failure_summary(g, res)
    ax = fig.axes[0]
    assert _title(ax) == (
        "Liczba stacji według stanu po awarii: awaria Morzyczyn 400/220/110 kV "
        "(pojemnościowy, α = 0, wyłączanie)"
    )
    # only the bar values: no components, S, names of the cut stations
    assert all(NUMBER.match(t) for t in _texts(ax)) and len(_texts(ax)) == 4
    assert [p.get_height() for p in ax.patches] == [1, 1, 2, 0]
    assert len({p.get_hatch() or "" for p in ax.patches}) == 4  # grayscale: four hatchings
    _assert_nothing_cut(fig)
    _assert_nothing_cut(fig, WINDOW)


def test_waves_chart_two_panels_one_wave_axis():
    g = _square()
    res = _run(g)
    assert charts.wave_series(g, res) == ([0, 1], [2, 2], [0, 2])
    fig = charts.chart_waves(g, res)
    top, low = fig.axes
    assert top.get_shared_x_axes().joined(top, low)
    assert _title(fig).endswith(
        "awaria Morzyczyn 400/220/110 kV (pojemnościowy, α = 0, wyłączanie)"
    )
    assert top.get_title(loc="left") == "Liczba połączeń wyłączonych w danej fali"
    assert low.get_title(loc="left") == "Liczba stacji odciętych (narastająco)"
    assert low.get_xlabel() == "fala kaskady (0 = wyłączenie stacji)"
    assert [p.get_height() for p in top.patches] == [2, 2]
    assert [p.get_height() for p in low.patches] == [0, 2]
    # wave 0 (with the station) has its own hatching; one series per panel, no legend
    assert top.patches[0].get_hatch() != top.patches[1].get_hatch()
    assert top.get_legend() is None and low.get_legend() is None
    for ax in (top, low):  # no "fale: … stop: … E/E₀"
        assert all(NUMBER.match(t) for t in _texts(ax))
    _assert_nothing_cut(fig)
    _assert_nothing_cut(fig, WINDOW)
    # degrade: the connections lengthened in a wave (overloaded after the wave before)
    deg = _run(g, overload=OVERLOAD_DEGRADE)
    waves, edges, cut = charts.wave_series(g, deg)
    assert edges[0] == 0 and edges[1:] == [len(s.overloaded_edges) for s in deg.steps[:-1]]
    assert edges[1] == 2
    fig = charts.chart_waves(g, deg)
    assert _title(fig).endswith("(pojemnościowy, α = 0, degradacja)")
    top = fig.axes[0]
    assert top.get_title(loc="left") == "Liczba połączeń przeciążonych (wydłużonych) w danej fali"


def test_supply_rule_off_warning_stays_on_both_charts():
    g = _square()
    res = _run(g, supply_rule=False)
    fig = charts.chart_failure_summary(g, res)
    ax = fig.axes[0]
    assert _title(ax).endswith("(pojemnościowy, α = 0, wyłączanie; reguła źródła wyłączona)")
    assert any("nikt nie jest liczony jako odcięty" in t for t in _texts(ax))
    _assert_nothing_cut(fig)
    fig = charts.chart_waves(g, res)
    low = fig.axes[1]
    assert any("nikt nie jest liczony jako odcięty" in t for t in _texts(low))
    assert low._left_title.get_fontsize() == fig.axes[0]._left_title.get_fontsize()
    _assert_nothing_cut(fig)
    _assert_nothing_cut(fig, WINDOW)


def test_betweenness_without_gain_is_only_a_message():
    g = _square()
    res = _run(g)
    after = SimpleNamespace(betweenness={n: 0.0 for n in g}, closeness={}, approximate=False)
    fig = charts.chart_betweenness_change(g, res, after)
    ax = fig.axes[0]
    assert not ax.axison and _texts(ax) == ["Żadna stacja nie zyskuje betweenness po tej awarii."]
    assert ax.texts[0].get_position() == (0.5, 0.5) and ax.texts[0].get_ha() == "center"
    assert _title(fig).startswith("Betweenness przed i po awarii: awaria Morzyczyn")
    _assert_nothing_cut(fig)


def test_before_after_charts_full_names_and_legend_inside():
    g = _square()
    res = _run(g)
    after = SimpleNamespace(
        betweenness={"S": 0.5, "b": 0.3, "c": 0.9},
        closeness={"S": 0.005, "b": 0.0, "c": 0.0},
        approximate=False,
    )
    bc = charts.chart_betweenness_change(g, res, after)
    assert _title(bc).startswith(
        "Betweenness przed i po awarii – stacje ze wzrostem (3): awaria Morzyczyn"
    )
    cc = charts.chart_closeness_change(g, res, after)
    ax = cc.axes[0]
    assert _title(cc).startswith(
        "Closeness przed i po awarii [1/km] – stacje ze spadkiem (3): awaria Morzyczyn"
    )
    labels = [t.get_text() for t in ax.get_yticklabels()]
    full = "110/15 kV Bardzo Długa Nazwa Stacji Przemysłowej Północ"
    assert full in labels and len(full) > 42  # not shortened any more, only the prefix dropped
    assert "Gryfino 110 kV" in labels
    assert _texts(ax) == ["0", "0"]  # closeness 0 after: the invisible bars are labelled
    for fig in (bc, cc):
        a = fig.axes[0]
        assert {p.get_hatch() or "" for p in a.patches} == {"///", ""}
        assert [t.get_text() for t in a.get_legend().get_texts()] == ["przed awarią", "po awarii"]
        _assert_nothing_cut(fig)
        _assert_nothing_cut(fig, WINDOW)
    full_list = SimpleNamespace(
        betweenness={n: 1.0 for n in g}, closeness={n: 0.0 for n in g}, approximate=True
    )
    a = charts.chart_betweenness_change(g, res, full_list, top=2).axes[0]
    assert "– 2 stacje o największym wzroście:" in _title(a.figure)
    assert "szacowane" in a.get_xlabel()


def test_save_writes_png_and_svg(tmp_path):
    g = _square()
    out = charts.save(charts.chart_failure_summary(g, _run(g)), tmp_path / "figures" / "summary")
    assert [p.name for p in out] == ["summary.png", "summary.svg"]
    assert all(p.stat().st_size > 0 for p in out)


AFTER = SimpleNamespace(
    betweenness={"S": 0.5, "b": 0.3, "c": 0.9},
    closeness={"S": 0.005, "b": 0.0, "c": 0.0},
    approximate=False,
)


@pytest.mark.parametrize("supply_rule", [True, False])
@pytest.mark.parametrize("titles", [True, False])
def test_every_chart_with_and_without_titles_nothing_cut_no_gap(titles, supply_rule):
    g = _square()
    res = _run(g, supply_rule=supply_rule)
    figs = _all_charts(g, res, AFTER, titles)
    assert len(figs) == 4
    for fig in figs:
        _assert_nothing_cut(fig)
        _assert_no_gap_on_top(fig)
        _assert_nothing_cut(fig, WINDOW)
        _assert_no_gap_on_top(fig, WINDOW)


def test_without_titles_only_the_chart_title_goes():
    g = _square()
    res = _run(g, supply_rule=False)
    summary, waves, bc, cc = _all_charts(g, res, AFTER, titles=False)
    assert summary.axes[0].get_title() == "" and summary._suptitle is None
    for fig in (waves, bc, cc):
        assert fig._suptitle is None and all(ax.get_title() == "" for ax in fig.axes)
    # the panel titles of the waves stay: they say what each axis counts
    top, low = waves.axes
    assert top.get_title(loc="left") == "Liczba połączeń wyłączonych w danej fali"
    assert low.get_title(loc="left") == "Liczba stacji odciętych (narastająco)"
    # the warning about the supply rule stays always
    for ax in (summary.axes[0], low):
        assert any("nikt nie jest liczony jako odcięty" in t for t in _texts(ax))
    # betweenness without a gain: the message alone
    flat = SimpleNamespace(betweenness={n: 0.0 for n in g}, closeness={}, approximate=False)
    msg = charts.chart_betweenness_change(g, res, flat, titles=False)
    assert msg._suptitle is None and _texts(msg.axes[0]) == [charts.ui_text.CHART_NO_BC_GAIN]


def test_chart_items_follow_the_tabs():
    g = _square()
    cap = _run(g)
    items = charts.chart_items(g, cap, AFTER)
    assert [(i.tab, i.stem, i.file) for i in items] == [
        ("Skutki awarii", "skutki_awarii", "summary"),
        ("Fale kaskady", "fale_kaskady", "waves"),
        ("Betweenness przed i po", "betweenness", "betweenness"),
        ("Closeness przed i po", "closeness", "closeness"),
    ]
    topo = run_cascade(g, Scenario(MODE_TOPOLOGICAL, ["a"]))
    assert [i.stem for i in charts.chart_items(g, topo, AFTER)] == [
        "skutki_awarii",
        "betweenness",
        "closeness",
    ]
    assert [i.stem for i in charts.chart_items(g, topo, None)] == ["skutki_awarii"]
    no_cc = SimpleNamespace(betweenness=AFTER.betweenness, closeness={}, approximate=True)
    assert [i.stem for i in charts.chart_items(g, topo, no_cc)][-1] == "betweenness"
    # every call draws a new figure: an export never touches the one shown in the window
    assert items[0].make(True) is not items[0].make(True)


@pytest.mark.parametrize("titles", [True, False])
def test_export_zip_png_300_dpi_and_svg_in_tab_order(tmp_path, titles):
    g = _square()
    items = charts.chart_items(g, _run(g), AFTER)
    path = tmp_path / "x" / "20261108_1200_awaria_a_wykresy.zip"
    names = charts.export_zip(items, path, titles)
    assert names == [
        "1_skutki_awarii.png",
        "1_skutki_awarii.svg",
        "2_fale_kaskady.png",
        "2_fale_kaskady.svg",
        "3_betweenness.png",
        "3_betweenness.svg",
        "4_closeness.png",
        "4_closeness.svg",
    ]
    with zipfile.ZipFile(path) as zf:
        assert zf.namelist() == names
        png = zf.read("1_skutki_awarii.png")
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        # pHYs chunk: pixels per metre = 300 dpi / 0.0254 m
        i = png.index(b"pHYs")
        assert int.from_bytes(png[i + 4 : i + 8], "big") == round(300 / 0.0254)
        assert b"<svg" in zf.read("4_closeness.svg")
