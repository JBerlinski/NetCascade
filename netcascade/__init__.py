"""NetCascade QGIS plugin entry point.

The folder ``netcascade/`` is the plugin: ``scripts/install_plugin.py`` copies it into the
QGIS profile together with a copy of NetworkX (``vendor/``). QGIS reads ``metadata.txt`` and
calls ``classFactory``. Map of the package:

* ``plugin.py`` – toolbar button, menu, panel registration;
* ``dock_widget.py`` – the panel (all widgets, session state, log);
* ``runner.py`` – QGIS work: read layers, make and style layers, write the output folder;
* ``styles.py`` – map symbols; ``charts.py`` – matplotlib figures; ``ui_text.py`` – Polish texts;
* ``runner_utils.py`` – small helper shared by runner and charts (no QGIS);
* ``deps.py`` – makes NetworkX importable in the QGIS Python;
* ``core/`` – all computations, without QGIS (see ``core/__init__.py``).
"""

from __future__ import annotations


def classFactory(iface):  # noqa: N802 - name required by QGIS
    """Return the plugin instance (called by QGIS)."""
    from netcascade.deps import ensure_networkx

    ensure_networkx()
    from netcascade.plugin import NetCascadePlugin

    return NetCascadePlugin(iface)
