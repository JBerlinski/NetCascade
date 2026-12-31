"""Matplotlib charts (PNG 300 dpi + SVG, grayscale-safe, Polish labels).

Every chart is a function returning a ``Figure``; the panel shows them as tabs of the chart
window "NetCascade – skutki awarii" (``dock_widget.ChartDialog``) and ``runner.save_outputs``
saves them with :func:`save` into ``figures/`` of the output folder:

* ``chart_failure_summary`` → ``summary``: number of stations by state after the failure
  (supplied / switched off / cut by this failure / without a source already before);
* ``chart_waves`` → ``waves`` (capacity model): two panels with one wave axis – connections
  switched off in each wave (wave 0 = with the station, other hatching; ``degrade``: connections
  overloaded and lengthened in each wave) and stations cut, cumulative;
* ``chart_betweenness_change`` → ``betweenness``: 10 stations that gain most betweenness after
  the failure (stations only – junctions stay in the layers); with no station that
  gains, a centred message instead of the axes;
* ``chart_closeness_change`` → ``closeness``: 10 stations that lose most closeness.

:func:`chart_items` lists the charts of one failure in the order of the tabs (``ChartItem``: tab
label, ZIP name, ``figures/`` name and a function that draws a new figure); the window, its ZIP
export (:func:`export_zip` – "Eksportuj wykresy do ZIP…", PNG 300 dpi + SVG, ``1_skutki_awarii``,
``2_fale_kaskady``, …) and ``runner.save_outputs`` all use it. Every chart function takes
``titles``: False drops the title of the whole chart (also the ``suptitle``), keeps the panel
titles of the waves chart (they describe the data axes) and always keeps the supply note;
the output folder gets the charts with titles, as before.

Rules of every chart: the title says what the data are, by the pattern
"<what> [<unit>]: awaria <stations> (<model>, α = …, <mode>)" (:func:`chart_title`; α and the
way of handling an overload – "wyłączanie" / "degradacja" – only in the capacity model; the
line breaks after the colon and at ``TITLE_WRAP`` characters); nothing on the chart but the
data, the axes, the bar values and – with two series – a legend inside the plot area (components, S, cut station
names, waves / stop / E/E₀ stay in the log and in ``run_metadata.json``); full station names on
the axes (only "Stacja elektroenergetyczna" and quotes dropped, :func:`_label`); constrained
layout, so nothing is cut in the window nor in the saved file; hatching on top of colour, so
the chart reads in grayscale. When the supply rule does not work, the summary title says so and
a note above the plot warns that nobody is counted as cut (the same note above the
"cut stations" panel of the waves chart).

Colours are the same as on the map (``styles.PALETTE`` / ``BLUES_5``), copied here so this
module does not import QGIS (charts are also made in tests without the QGIS styles).
"""

from __future__ import annotations

import io
import re
import textwrap
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg", force=False)
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator  # noqa: E402

from netcascade import ui_text  # noqa: E402

#: same colours as the map symbols (styles.PALETTE / styles.BLUES_5); kept here so that
#: charts.py does not import QGIS
PAL = {
    "station": "#0072B2",
    "failed": "#D55E00",
    "cut": "#E69F00",
    "nosource": "#d0d0d0",
    "overload": "#CC79A7",
    "overloaded": "#E7B5D3",
}
BLUES = ["#eff3ff", "#bdd7e7", "#6baed6", "#3182bd", "#08519c"]
#: hatching of each category – the same on every chart, so it reads in grayscale
HATCH = {
    "station": "",
    "failed": "xxx",
    "cut": "///",
    "nosource": "...",
    "overload": "\\\\\\",
    "before": "///",
    "after": "",
}
#: width of the saved figures [in]; the window shows them at its own size (constrained layout)
FIG_WIDTH = 7.4
#: characters per title line (10 pt bold at FIG_WIDTH, with a margin for wide letters)
TITLE_WRAP = 70
from netcascade.core.cascade import MODE_CAPACITY, node_state_code  # noqa: E402
from netcascade.runner_utils import fmt_g, fmt_pl  # noqa: E402

plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.sans-serif": ["Arial", "Liberation Sans", "DejaVu Sans"],
        "font.size": 9,
        "axes.titlesize": 10,
        "axes.titleweight": "bold",
        "axes.grid": True,
        "grid.alpha": 0.3,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "hatch.linewidth": 0.6,
        "savefig.bbox": "tight",
        "savefig.pad_inches": 0.08,
    }
)


def _figure(height: float) -> Figure:
    """Return an empty figure with constrained layout (titles, labels, legend never cut)."""
    try:
        return Figure(figsize=(FIG_WIDTH, height), layout="constrained")
    except TypeError:  # matplotlib < 3.5
        return Figure(figsize=(FIG_WIDTH, height), constrained_layout=True)


_PREFIX = re.compile(r"^\s*(pod)?stacja\s+(elektro)?energetyczna\s*", re.IGNORECASE)


def _label(graph: Any, n: str) -> str:
    """Return the full name of a node without "Stacja elektroenergetyczna" and quotes.

    Nodes without a name: their kind and id ("stacja X0003"). Never shortened.
    """
    d = graph.nodes[n]
    name = re.sub(r'["„”]', "", _PREFIX.sub("", d.get("name") or "")).strip()
    if not name:
        name = {"junction": "rozgałęzienie", "boundary": "węzeł graniczny"}.get(d["kind"], "stacja")
        name = f"{name} {n}"
    return name


def failure_names(graph: Any, result: Any) -> str:
    """Names of the failed stations for a title: "Morzyczyn 400/220/110 kV", "A, B, C (+2)"."""
    names = [_label(graph, n) for n in result.scenario.initial_nodes if n in graph]
    k = ui_text.CHART_MAX_NAMES
    if len(names) > k:
        return ", ".join(names[:k]) + f" (+{len(names) - k})"
    return ", ".join(names)


def chart_title(graph: Any, result: Any, what: str, supply_tag: bool = False) -> str:
    """Title by the pattern "<what>: awaria <stations> (<model>, α = …, <mode>)", one line.

    α and the way of handling an overload ("wyłączanie" / "degradacja") only in the capacity
    model. ``supply_tag``: add "; reguła źródła wyłączona" (or "; sieć
    bez źródeł") inside the brackets when the supply rule does not work.
    """
    sc = result.scenario
    model = ui_text.CHART_MODEL[sc.mode].format(
        alpha=fmt_g(sc.alpha), overload=ui_text.CHART_OVERLOAD.get(sc.overload, sc.overload)
    )
    tag = ui_text.CHART_SUPPLY_TAG.get(_supply_status(result), "") if supply_tag else ""
    return ui_text.CHART_TITLE.format(
        what=what, names=failure_names(graph, result), model=model, tag=tag
    )


def _wrap_title(title: str) -> str:
    """Break the title after "<what>:" and wrap longer lines (names of many stations)."""
    what, sep, rest = title.partition(": awaria ")
    if not sep:
        return "\n".join(textwrap.wrap(title, TITLE_WRAP))
    lines = textwrap.wrap(what + ":", TITLE_WRAP) + textwrap.wrap("awaria " + rest, TITLE_WRAP)
    return "\n".join(lines)


def _bar_values(ax: Any, bars: Any) -> None:
    """Write the value above every bar (Polish format)."""
    for b in bars:
        ax.annotate(
            fmt_pl(b.get_height()),
            (b.get_x() + b.get_width() / 2, b.get_height()),
            ha="center",
            va="bottom",
            fontsize=8,
            xytext=(0, 2),
            textcoords="offset points",
        )


def _headroom(ax: Any, top: float) -> None:
    """Leave room above the highest bar for its value; whole numbers on the axis."""
    ax.set_ylim(0, max(top, 1) * 1.18)
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))


def chart_failure_summary(graph: Any, result: Any, titles: bool = True) -> Figure:
    """Bars: number of stations supplied / switched off / cut by this failure / without a source.

    ``titles=False``: no chart title (export "bez tytułów"); the supply note stays.
    """
    stations = [n for n, d in graph.nodes(data=True) if d["kind"] == "station"]
    codes = [node_state_code(result.node_state[n]) for n in stations]
    keys = ("station", "failed", "cut", "nosource")
    values = [codes.count(c) for c in ("ok", "initial", "cut", "nosource")]
    fig = _figure(3.9)
    ax = fig.add_subplot(111)
    bars = ax.bar(
        ui_text.CHART_SUMMARY_BARS,
        values,
        color=[PAL[k] for k in keys],
        edgecolor="#1a1a1a",
        hatch=[HATCH[k] for k in keys],
    )
    _bar_values(ax, bars)
    _headroom(ax, max(values))
    ax.set_ylabel(ui_text.CHART_SUMMARY_YLABEL)
    if titles:
        ax.set_title(
            _wrap_title(chart_title(graph, result, ui_text.CHART_TITLE_SUMMARY, supply_tag=True))
        )
    _supply_note(ax, result)
    ax.grid(axis="x", visible=False)
    return fig


def wave_series(graph: Any, result: Any) -> tuple[list[int], list[int], list[int]]:
    """Numbers of the waves chart: (waves, connections per wave, stations cut cumulative).

    Connections: ``remove`` – switched off in the wave (``failed_step``; wave 0: with the failed
    station);
    ``degrade`` – lengthened in the wave, i.e. overloaded after the wave before (wave 0: none).
    Stations cut: cut by this failure up to the wave (without the failed ones and those without
    a source already before).
    """
    steps = result.steps
    stations = [n for n, d in graph.nodes(data=True) if d["kind"] == "station"]
    if result.scenario.overload == "degrade":
        edges = [0] + [len(s.overloaded_edges) for s in steps[:-1]]
    else:
        # from the connection states: ``Step.failed_edges`` of step 0 holds only the connections
        # switched off by themselves, not those of the failed station
        fs = [st.get("failed_step") for st in result.edge_state.values() if st.get("failed")]
        edges = [fs.count(s.step) for s in steps]
    cut = []
    for s in steps:
        cut.append(
            sum(
                1
                for n in stations
                if (st := result.node_state[n]).get("cut_step") is not None
                and st["cut_step"] <= s.step
                and not st.get("unsupplied_before")
                and not st.get("failed")
            )
        )
    return [s.step for s in steps], edges, cut


def chart_waves(graph: Any, result: Any, titles: bool = True) -> Figure:
    """Capacity model: two panels over the waves – connections per wave and stations cut.

    One series per panel, so no legend; wave 0 (the failed station) has its own hatching.
    ``titles=False``: no title of the whole figure;
    the panel titles stay – they say what each axis counts.
    """
    waves, edges, cut = wave_series(graph, result)
    degrade = result.scenario.overload == "degrade"
    fig = _figure(5.0)
    ax_e, ax_c = fig.subplots(2, 1, sharex=True)
    if titles:
        fig.suptitle(
            _wrap_title(chart_title(graph, result, ui_text.CHART_TITLE_WAVES)),
            fontsize=10,
            fontweight="bold",
        )
    first = "overload" if degrade else "failed"
    bars = ax_e.bar(
        waves,
        edges,
        0.6,
        color=[PAL[first]] + [PAL["overload"]] * (len(waves) - 1),
        edgecolor="#1a1a1a",
        hatch=[HATCH[first]] + [HATCH["overload"]] * (len(waves) - 1),
    )
    _bar_values(ax_e, bars)
    _headroom(ax_e, max(edges))
    ax_e.set_title(
        ui_text.CHART_WAVES_DEGRADED if degrade else ui_text.CHART_WAVES_OFF,
        loc="left",
        fontsize=9,
    )
    ax_e.set_ylabel(ui_text.CHART_WAVES_EDGES_YLABEL)
    bars = ax_c.bar(waves, cut, 0.6, color=PAL["cut"], edgecolor="#1a1a1a", hatch=HATCH["cut"])
    _bar_values(ax_c, bars)
    _headroom(ax_c, max(cut))
    ax_c.set_title(ui_text.CHART_WAVES_CUT, loc="left", fontsize=9)
    ax_c.set_ylabel(ui_text.CHART_WAVES_CUT_YLABEL)
    _supply_note(ax_c, result, loc="left", fontsize=9)
    ax_c.set_xticks(waves, [str(w) for w in waves])
    ax_c.set_xlabel(ui_text.CHART_WAVES_XLABEL)
    for ax in (ax_e, ax_c):
        ax.grid(axis="x", visible=False)
    return fig


def _supply_status(result: Any) -> str:
    """``active`` / ``off`` / ``no_sources`` of the run (older results: ``active``)."""
    return getattr(result, "supply_status", "active")


def _supply_note(ax: Any, result: Any, loc: str = "center", fontsize: float | None = None) -> None:
    """Write above the plot that nobody is counted as cut when the supply rule did not work.

    Without it, the bar "stacje odcięte" at 0 reads as "the failure cut nobody off".
    """
    note = ui_text.CHART_SUPPLY_NOTES.get(_supply_status(result))
    if note:
        if ax.get_title(loc=loc):  # room for the note between the title and the plot
            size = {} if fontsize is None else {"fontsize": fontsize}
            ax.set_title(ax.get_title(loc=loc), loc=loc, pad=26, **size)
        ax.text(
            0.0,
            1.02,
            "Uwaga: " + note.replace("; ", ";\n", 1),  # two lines: fits the width of the plot
            transform=ax.transAxes,
            ha="left",
            va="bottom",
            fontsize=7.5,
            color=PAL["failed"],
            fontweight="bold",
        )


def _before_after(
    graph: Any, rows: list, title: str | None, xlabel: str, empty: str | None = None
) -> Figure:
    """Horizontal bars "before" (light, hatched) and "after" (dark) for the given stations.

    ``rows``: ``(node, before, after)``, first row on top. No rows: a centred message ``empty``
    under the title instead of the axes. The title is the figure's (``suptitle``); ``title``
    None = no title (export "bez tytułów").
    """
    fig = _figure(0.42 * max(len(rows), 3) + 1.9 if rows else 2.4)
    ax = fig.add_subplot(111)
    # over the whole figure, not over the axes: long station names push the axes to the right
    # and a title centred over them would stick out of the figure
    if title:
        fig.suptitle(_wrap_title(title), fontsize=10, fontweight="bold")
    if not rows:
        ax.set_axis_off()
        ax.text(0.5, 0.5, empty or "", transform=ax.transAxes, ha="center", va="center")
        return fig
    labels = [_label(graph, n) for n, _, _ in rows][::-1]
    before = [b for _, b, _ in rows][::-1]
    after = [a for _, _, a in rows][::-1]
    y = range(len(rows))
    h = 0.38
    ax.barh(
        [i + h / 2 for i in y],
        before,
        h,
        color=BLUES[1],
        edgecolor="#1a1a1a",
        hatch=HATCH["before"],
        label=ui_text.CHART_BEFORE,
    )
    bars = ax.barh(
        [i - h / 2 for i in y],
        after,
        h,
        color=BLUES[4],
        edgecolor="#1a1a1a",
        hatch=HATCH["after"],
        label=ui_text.CHART_AFTER,
    )
    for b in bars:  # a station cut off has closeness 0 after: say it, the bar is invisible
        if b.get_width() == 0:
            ax.annotate(
                "0",
                (0, b.get_y() + b.get_height() / 2),
                xytext=(3, 0),
                textcoords="offset points",
                ha="left",
                va="center",
                fontsize=8,
            )
    ax.xaxis.set_major_formatter(FuncFormatter(_decimal_comma))
    ax.set_yticks(list(y))
    ax.set_yticklabels(labels, fontsize=8)
    ax.set_ylim(-0.6, len(rows) - 0.4)
    top = max(before + after) or 1.0
    ax.set_xlim(0, top * 1.32)  # an empty strip on the right for the legend
    ax.set_xlabel(xlabel)
    ax.legend(loc="best", fontsize=8, framealpha=0.95)
    ax.grid(axis="y", visible=False)
    return fig


def _decimal_comma(value: float, _pos: Any = None) -> str:
    """Tick label with a decimal comma: 0,002."""
    return f"{value:g}".replace(".", ",")


def _rows_text(templates: tuple[str, str], n: int, top: int) -> str:
    """Return "10 stacji o największym wzroście" for a full list, else "stacje ze wzrostem (3)"."""
    if n < top:
        return templates[1].format(n=n)
    one, few, many = ui_text.STATION_FORMS
    form = (
        one
        if top == 1
        else few
        if top % 10 in (2, 3, 4) and top % 100 not in (12, 13, 14)
        else many
    )
    return templates[0].format(n=top, stations=form)


def chart_betweenness_change(
    graph: Any, result: Any, after: Any, top: int = 10, titles: bool = True
) -> Figure:
    """Horizontal bars: betweenness before and after for the stations that gain most (ties by name).

    Stations only; with no station that gains, only a centred message.
    """
    from netcascade.runner_utils import top_changes

    rows = top_changes(graph, after, top)
    what = ui_text.CHART_TITLE_BC.format(rows=_rows_text(ui_text.CHART_ROWS_BC, len(rows), top))
    xlabel = (
        ui_text.CHART_BC_XLABEL_APPROX
        if getattr(after, "approximate", False)
        else ui_text.CHART_BC_XLABEL
    )
    if not rows:
        what = what.split(" – ")[0]
    title = chart_title(graph, result, what) if titles else None
    return _before_after(graph, rows, title, xlabel, ui_text.CHART_NO_BC_GAIN)


def chart_closeness_change(
    graph: Any, result: Any, after: Any, top: int = 10, titles: bool = True
) -> Figure:
    """Horizontal bars: closeness before and after for the stations that lose most (ties by name)."""
    from netcascade.runner_utils import top_closeness_drops

    rows = top_closeness_drops(graph, after, top)
    what = ui_text.CHART_TITLE_CC.format(rows=_rows_text(ui_text.CHART_ROWS_CC, len(rows), top))
    title = chart_title(graph, result, what) if titles else None
    return _before_after(graph, rows, title, ui_text.CHART_CC_XLABEL)


def save(fig: Figure, base: Path) -> list[Path]:
    """Save as ``<base>.png`` (300 dpi) and ``<base>.svg``."""
    base.parent.mkdir(parents=True, exist_ok=True)
    out = [base.with_suffix(".png"), base.with_suffix(".svg")]
    fig.savefig(out[0], dpi=300)
    fig.savefig(out[1])
    return out


@dataclass
class ChartItem:
    """One chart of a failure: tab of the window, names of its files and how to draw it.

    ``tab`` – tab label in the chart window; ``stem`` – file name in the ZIP export (after the
    tab number, e.g. ``1_skutki_awarii``); ``file`` – name in ``figures/`` of the output folder;
    ``make(titles)`` – draws a new figure (each call a new one, so an export never changes the
    figure shown in the window).
    """

    tab: str
    stem: str
    file: str
    make: Callable[[bool], Figure]


def chart_items(graph: Any, result: Any, after: Any = None) -> list[ChartItem]:
    """Return the charts of one failure, in the order of the tabs of the chart window.

    Summary always; waves in the capacity model only; betweenness when the measures after the
    failure exist; closeness when they include closeness (not for big networks). The same list
    feeds the window (``dock_widget.ChartDialog``), the ZIP export and ``runner.save_outputs``.
    """
    tabs = ui_text.CHART_TABS
    items = [
        ChartItem(
            *tabs["summary"], "summary", lambda t: chart_failure_summary(graph, result, titles=t)
        )
    ]
    if result.scenario.mode == MODE_CAPACITY:
        items.append(ChartItem(*tabs["waves"], "waves", lambda t: chart_waves(graph, result, t)))
    if after is not None:
        items.append(
            ChartItem(
                *tabs["betweenness"],
                "betweenness",
                lambda t: chart_betweenness_change(graph, result, after, titles=t),
            )
        )
        if after.closeness:
            items.append(
                ChartItem(
                    *tabs["closeness"],
                    "closeness",
                    lambda t: chart_closeness_change(graph, result, after, titles=t),
                )
            )
    return items


def zip_names(items: list[ChartItem]) -> list[str]:
    """File names in the ZIP export: ``<tab number>_<stem>.png`` and ``.svg``, in tab order."""
    return [f"{i}_{it.stem}.{ext}" for i, it in enumerate(items, 1) for ext in ("png", "svg")]


def export_zip(items: list[ChartItem], path: Path, titles: bool = True) -> list[str]:
    """Write every chart as PNG (300 dpi) and SVG into the ZIP file ``path``; return the names.

    Each chart is drawn anew by ``item.make(titles)`` at the size of the saved files, so the
    figures in the window stay as they are.
    """
    names = zip_names(items)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, it in enumerate(items):
            fig = it.make(titles)
            for name, kw in zip(names[2 * i : 2 * i + 2], ({"dpi": 300}, {}), strict=True):
                buf = io.BytesIO()
                fig.savefig(buf, format=name.rsplit(".", 1)[1], **kw)
                zf.writestr(name, buf.getvalue())
    return names
