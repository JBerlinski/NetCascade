"""Small helpers shared by the runner and the charts (no QGIS imports, so tests can use them).

Numbers shown to the user (log, legends, charts, messages) are written the Polish way by
:func:`fmt_pl`: a space between thousands and a decimal comma ("3 027,6 km", not "3,028 km").

Both lists "largest changes after the failure" (betweenness gains – log "Trasy przejmują", chart
"Betweenness przed i po awarii"; closeness drops – chart "Closeness przed i po awarii") break ties
the same way:
equal change (to 6 decimals, the precision of the layer fields) → alphabetically by station name,
nodes without a name by id. Without the rule two stations with the same change could
swap places between runs of the same data.

Both lists hold **stations only** (``kind == "station"``: a name, or the id of a station without
a name): junctions (``J…``) and boundary nodes (``B…``) say nothing to a reader of the log or the
chart, so they stay only in the layer fields ``bc_*`` / ``cc_*``. The betweenness list
holds only stations that gain (increase > 0 at 6 decimals).
"""

from __future__ import annotations

from typing import Any

#: Polish alphabet order for the tie rule ("Łobez" after "Lubin", "Świnoujście" after "Szczecin")
_PL = "aąbcćdeęfghijklłmnńoóprsśtuvwxyzźż"
_PL_RANK = {ch: i for i, ch in enumerate(_PL)}
#: decimals at which two changes count as equal (fields bc_* / cc_* are rounded to 6 decimals)
TIE_DECIMALS = 6


def fmt_pl(value: float | int, decimals: int = 0) -> str:
    """Polish number format: thousands separated by a space, decimal comma ("3 027,6").

    ``decimals`` digits after the comma (0 = whole number, rounded). Integers and floats alike.
    """
    text = f"{value:,.{decimals}f}"
    return text.replace(",", " ").replace(".", ",")


def fmt_g(value: float) -> str:
    """Write a parameter as typed (no trailing zeros, ``:g``), the Polish way: 0,2 / 150 / 1 000."""
    if float(value).is_integer():
        return fmt_pl(value, 0)
    return f"{value:g}".replace(".", ",")


def polish_key(text: str) -> tuple:
    """Sort key: Polish alphabetical order, case-insensitive; other characters after the letters."""
    return tuple(
        (0, _PL_RANK[ch]) if ch in _PL_RANK else (1, ord(ch)) for ch in (text or "").lower()
    )


def station_label(graph: Any, node: str) -> str:
    """Name of a node for the tie rule: station name, else the node id."""
    return graph.nodes[node].get("name") or str(node)


def top_changes(graph: Any, after: Any, n: int = 10) -> list[tuple[str, float, float]]:
    """Return the stations with the largest betweenness increase after the failure.

    Rows ``(node, before, after)``; ``before`` is the ``bc`` stored on the intact graph,
    ``after`` comes from ``runner.failure_centrality``. Only stations (``kind == "station"``)
    whose betweenness grows (to 6 decimals): junctions and boundary nodes stay in the layer
    fields only. Ties (same increase to 6 decimals): alphabetically by name.
    Used by the log ("Trasy przejmują"), by ``charts.chart_betweenness_change`` and
    by ``scripts/control_numbers.py``.
    """
    rows = [
        (k, graph.nodes[k].get("bc") or 0.0, v)
        for k, v in after.betweenness.items()
        if k in graph
        and graph.nodes[k].get("kind") == "station"
        and round(v - (graph.nodes[k].get("bc") or 0.0), TIE_DECIMALS) > 0
    ]
    rows.sort(
        key=lambda t: (-round(t[2] - t[1], TIE_DECIMALS), polish_key(station_label(graph, t[0])))
    )
    return rows[:n]


def top_closeness_drops(graph: Any, after: Any, n: int = 10) -> list[tuple[str, float, float]]:
    """Return the stations whose closeness fell most after the failure.

    Rows ``(node, before, after)``, largest drop first; stations only, like
    :func:`top_changes`; ties (same change to 6 decimals):
    alphabetically by name. Used by ``charts.chart_closeness_change``.
    """
    rows = [
        (k, graph.nodes[k].get("closeness") or 0.0, v)
        for k, v in after.closeness.items()
        if k in graph and graph.nodes[k]["kind"] == "station"
    ]
    rows.sort(
        key=lambda t: (round(t[2] - t[1], TIE_DECIMALS), polish_key(station_label(graph, t[0])))
    )
    return rows[:n]
