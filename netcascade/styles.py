"""QGIS renderers: one symbol system for every layer of the plugin.

Rules (Bertin's visual variables):

- qualitative information (node kind, failure state) -> hue and shape,
- quantitative information (betweenness, closeness) -> lightness of ONE hue (sequential
  ColorBrewer "Blues", 5 classes), symbol size constant,
- the network is the background: thin neutral grey lines; the theme is drawn on top,
- one palette everywhere (maps and charts): Okabe-Ito colours, safe for colour-blind readers,
- the triangle is reserved for the failed node; boundary nodes are diamonds.

Which function styles which layer (called by ``runner.py`` right after the layer is made):

* ``apply_network_node_style`` – *Sieć – węzły*, by field ``style``: station (blue circle),
  unnamed station (white circle, blue outline), boundary node (green diamond), junction
  (small grey square);
* ``apply_network_edge_style`` – *Sieć – połączenia*: thin grey background line;
* ``apply_state_node_style`` – *Awaria – stan węzłów*, by field ``sym``: switched-off station
  (vermilion triangle, drawn on top), cut station (orange circle), no source before (pale
  grey), boundary node (green diamond); supplied stations are hidden (shown by the measure
  layers);
* ``apply_state_edge_style`` – *Awaria – stan połączeń*, by field ``state``: colour only,
  solid lines;
* ``apply_measure_style`` – *Awaria – betweenness / closeness stacji zasilanych* (after the
  failure) and *… przed awarią* (before): Blues classes with the same limits (``jenks_limits``
  on the values of both maps together).

Legend labels come from ``ui_text``; numbers in legends use a decimal comma (``fmt``).
"""

from __future__ import annotations

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsClassificationJenks,
    QgsFillSymbol,
    QgsGraduatedSymbolRenderer,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsRendererCategory,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtGui import QColor

from netcascade import runner_utils, ui_text

# --------------------------------------------------------------------------- palette

#: the only colours used by the plugin (Okabe-Ito categorical + neutral greys)
PALETTE = {
    "station": "#0072B2",  # blue: stations
    "boundary": "#009E73",  # bluish green: boundary nodes (supply from outside)
    "failed": "#D55E00",  # vermilion: switched-off node and its connections
    "cut": "#E69F00",  # orange: part of the network cut off from every source
    "overload": "#CC79A7",  # reddish purple: connection switched off by overload (capacity mode)
    "overloaded": "#E7B5D3",  # tint of the same hue: overloaded but still working
    "line": "#8c8c8c",  # neutral grey: network lines (background)
    "junction": "#bdbdbd",  # light grey: branch points
    "nosource": "#d0d0d0",  # pale grey: fragment without a source already before the failure
    "outline": "#1a1a1a",  # dark outline: keeps light symbols visible on white and dark maps
    "white": "#ffffff",
}
#: ColorBrewer "Blues", 5 classes (sequential, single hue): betweenness and closeness
BLUES_5 = ["#eff3ff", "#bdd7e7", "#6baed6", "#3182bd", "#08519c"]

STATION_SIZE = "2.4"
OUTLINE_W = "0.2"
LINE_W = "0.4"
THEME_LINE_W = "0.8"


def _marker(
    shape: str,
    fill: str,
    size: str = STATION_SIZE,
    outline: str | None = None,
    outline_w: str = OUTLINE_W,
) -> dict:
    return {
        "name": shape,
        "size": size,
        "color": fill,
        "outline_color": outline or PALETTE["outline"],
        "outline_width": outline_w,
    }


# --------------------------------------------------------------------------- network (step 1)

KIND_STYLE = {
    "station": _marker("circle", PALETTE["station"]),
    "station_unnamed": _marker(
        "circle", PALETTE["white"], outline=PALETTE["station"], outline_w="0.6"
    ),
    "boundary": _marker("diamond", PALETTE["boundary"], size="3.0"),
    "junction": _marker(
        "square", PALETTE["junction"], size="1.3", outline="#6d6d6d", outline_w="0.15"
    ),
}

# --------------------------------------------------------------------------- failure (step 2)

#: node symbols of the failure map, by the field ``sym`` (state, or "boundary" for sources)
STATE_NODE_STYLE = {
    "initial": _marker("triangle", PALETTE["failed"], size="4.4"),
    "cut": _marker("circle", PALETTE["cut"]),
    "nosource": _marker("circle", PALETTE["nosource"], outline="#6d6d6d"),
    "boundary": _marker("diamond", PALETTE["boundary"], size="3.0"),
    "ok": _marker("circle", PALETTE["white"], size="1.0"),
}
#: drawing order inside the failure node layer (first = bottom): the failed node on top
STATE_DRAW_ORDER = ["ok", "nosource", "boundary", "cut", "initial"]
#: supplied nodes are not drawn here: the measure layers (blue classes) show them
STATE_NODE_VISIBLE = {"initial", "cut", "nosource", "boundary"}

STATE_EDGE_STYLE = {
    "ok": {"color": PALETTE["line"], "width": LINE_W, "line_style": "solid"},
    "initial": {"color": PALETTE["failed"], "width": THEME_LINE_W, "line_style": "solid"},
    "overload_off": {"color": PALETTE["overload"], "width": THEME_LINE_W, "line_style": "solid"},
    "overloaded": {"color": PALETTE["overloaded"], "width": THEME_LINE_W, "line_style": "solid"},
    "cut": {"color": PALETTE["cut"], "width": THEME_LINE_W, "line_style": "solid"},
    "nosource": {"color": PALETTE["nosource"], "width": LINE_W, "line_style": "solid"},
}


# --------------------------------------------------------------------------- helpers


def _categorized(
    layer: QgsVectorLayer,
    field: str,
    styles: dict,
    labels: dict,
    line: bool = False,
    visible: set | None = None,
) -> None:
    """Categorised renderer: one symbol per value of ``field``; values outside ``visible`` hidden."""
    cats = []
    for value, props in styles.items():
        sym = QgsLineSymbol.createSimple(props) if line else QgsMarkerSymbol.createSimple(props)
        render = visible is None or value in visible
        cats.append(QgsRendererCategory(value, sym, labels.get(value, value), render))
    layer.setRenderer(QgsCategorizedSymbolRenderer(field, cats))
    layer.triggerRepaint()


def fmt(value: float, decimals: int) -> str:
    """Polish number format for legends and the log: space between thousands, decimal comma."""
    return runner_utils.fmt_pl(value, decimals)


def _decimals(hi: float) -> int:
    """Enough decimals to tell the class limits apart (3 for 0-1 shares, 4 for 1/km)."""
    return 4 if hi < 0.1 else 3


def jenks_limits(values: list[float], n: int = 5) -> list[tuple[float, float]]:
    """Natural-breaks (Jenks) classes of ``values``: ``[(lower, upper), …]``, at most ``n``.

    The measure layers pass the values before *and* after the failure together, so the maps
    before and after share one legend (Brewer and Pickle 2002).
    """
    if not values:
        return []
    return [
        (c.lowerBound(), c.upperBound())
        for c in QgsClassificationJenks().classes(sorted(values), n)
    ]


def _blues(layer: QgsVectorLayer, field: str, limits: list[tuple[float, float]]) -> None:
    """Classes with the given limits in ColorBrewer Blues, constant symbol size.

    The same ``limits`` on the layers before and after the failure = one legend.
    """
    r = QgsGraduatedSymbolRenderer(field)
    r.setSourceSymbol(QgsMarkerSymbol.createSimple(_marker("circle", BLUES_5[0])))
    r.setClassificationMethod(QgsClassificationJenks())
    for lo, hi in limits:
        r.addClassLowerUpper(lo, hi)
    ranges = r.ranges()
    dec = _decimals(max((x.upperValue() for x in ranges), default=1.0))
    for i, rng in enumerate(ranges):
        sym = rng.symbol().clone()
        sym.setColor(QColor(BLUES_5[min(i, len(BLUES_5) - 1)]))
        r.updateRangeSymbol(i, sym)
        r.updateRangeLabel(i, f"{fmt(rng.lowerValue(), dec)} – {fmt(rng.upperValue(), dec)}")
    layer.setRenderer(r)
    layer.triggerRepaint()


# --------------------------------------------------------------------------- public


def apply_network_node_style(layer: QgsVectorLayer) -> None:
    """Station / unnamed station / boundary / junction by hue and shape (field ``style``)."""
    labels = dict(ui_text.KIND_LABELS)
    labels["station_unnamed"] = ui_text.STATION_ORIGIN_LABELS["line_end"]
    _categorized(layer, "style", KIND_STYLE, labels)


def style_region(layer: QgsVectorLayer) -> None:
    """Draw the study area (layer ``region``): no fill, a thin dashed grey outline."""
    layer.setRenderer(
        QgsSingleSymbolRenderer(
            QgsFillSymbol.createSimple(
                {
                    "style": "no",
                    "outline_color": PALETTE["line"],
                    "outline_width": LINE_W,
                    "outline_style": "dash",
                }
            )
        )
    )
    layer.triggerRepaint()


def apply_network_edge_style(layer: QgsVectorLayer) -> None:
    """Style network lines as a neutral background."""
    layer.setRenderer(
        QgsSingleSymbolRenderer(
            QgsLineSymbol.createSimple({"color": PALETTE["line"], "width": LINE_W})
        )
    )
    layer.triggerRepaint()


def apply_state_node_style(layer: QgsVectorLayer) -> None:
    """Style failed node (triangle), cut stations, sourceless fragments, boundary nodes."""
    _categorized(
        layer, "sym", STATE_NODE_STYLE, ui_text.STATE_SYMBOL_LABELS, visible=STATE_NODE_VISIBLE
    )


def apply_state_edge_style(layer: QgsVectorLayer) -> None:
    """Style the connections after the failure: colour only, solid lines."""
    _categorized(layer, "state", STATE_EDGE_STYLE, ui_text.STATE_EDGE_LABELS, line=True)


def apply_measure_style(
    layer: QgsVectorLayer, field: str, limits: list[tuple[float, float]]
) -> None:
    """Betweenness / closeness before or after the failure: Blues classes, constant size.

    ``limits``: class limits from ``jenks_limits`` on the values before and after the failure
    together – the same for the map before and the map after.
    """
    _blues(layer, field, limits)


def class_limits(layer: QgsVectorLayer) -> list[list[float]]:
    """Lower and upper limit of every class of a graduated layer (for ``run_metadata.json``)."""
    r = layer.renderer()
    if not isinstance(r, QgsGraduatedSymbolRenderer):
        return []
    return [[x.lowerValue(), x.upperValue()] for x in r.ranges()]
