"""Shared fixtures: one QgsApplication per test session (a second instance crashes Qt).

The ``app`` fixture is requested only by the QGIS tests; without PyQGIS it skips them, so
``uv run pytest`` works on any machine. The prefix ``/usr`` matches QGIS on Linux/CI.
"""

import pytest


@pytest.fixture(scope="session")
def app():
    qgis_core = pytest.importorskip("qgis.core")
    qgis_core.QgsApplication.setPrefixPath("/usr", True)
    a = qgis_core.QgsApplication([], True)
    a.initQgis()
    yield a
    a.exitQgis()
