"""Plugin registration: toolbar icon, menu entry and the dock panel.

QGIS calls ``classFactory`` (``__init__.py``) → :class:`NetCascadePlugin`. ``initGui`` adds the
toolbar button and the menu entry *Wtyczki → NetCascade* and creates the panel (hidden until
the button is clicked); ``unload`` removes them (plugin reload / disable). Python ``logging``
of the logger ``NetCascade`` is forwarded to the QGIS message log, tab *NetCascade*.
"""

from __future__ import annotations

import logging
from pathlib import Path

from qgis.core import Qgis, QgsApplication, QgsMessageLog
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction

from netcascade import ui_text
from netcascade.dock_widget import NetCascadeDock


class _QgisLogHandler(logging.Handler):
    """Forward Python logging to the QGIS message log panel (tab NetCascade)."""

    def emit(self, record: logging.LogRecord) -> None:
        level = Qgis.Warning if record.levelno >= logging.WARNING else Qgis.Info
        if record.levelno >= logging.ERROR:
            level = Qgis.Critical
        QgsMessageLog.logMessage(self.format(record), ui_text.PLUGIN_NAME, level)


class NetCascadePlugin:
    """QGIS plugin object."""

    def __init__(self, iface) -> None:
        self.iface = iface
        self.dock: NetCascadeDock | None = None
        self.action: QAction | None = None
        log = logging.getLogger("NetCascade")
        if not any(isinstance(h, _QgisLogHandler) for h in log.handlers):
            handler = _QgisLogHandler()
            handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
            log.addHandler(handler)
            log.setLevel(logging.INFO)

    def initGui(self) -> None:  # noqa: N802 - QGIS API
        icon = QIcon(str(Path(__file__).parent / "icon.svg"))
        self.action = QAction(icon, ui_text.MENU_ENTRY, self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.triggered.connect(self.toggle)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu(ui_text.PLUGIN_NAME, self.action)
        self.dock = NetCascadeDock(self.iface)
        self.iface.addDockWidget(Qt.RightDockWidgetArea, self.dock)
        self.dock.visibilityChanged.connect(self.action.setChecked)
        self.dock.hide()

    def toggle(self, checked: bool) -> None:
        """Show or hide the panel (toolbar button / menu entry)."""
        if self.dock is not None:
            self.dock.setVisible(checked)

    def unload(self) -> None:
        if self.action is not None:
            self.iface.removeToolBarIcon(self.action)
            self.iface.removePluginMenu(ui_text.PLUGIN_NAME, self.action)
        if self.dock is not None:
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
        QgsApplication.processEvents()
