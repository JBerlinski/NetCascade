"""Make sure NetworkX is importable inside the QGIS Python.

QGIS does not ship NetworkX. ``scripts/install_plugin.py`` places a copy in
``netcascade/vendor/``; this module adds that folder to ``sys.path`` when the
system import fails and reports a readable error otherwise.
"""

from __future__ import annotations

import sys
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parent / "vendor"


def ensure_networkx() -> None:
    """Import NetworkX, falling back to the vendored copy.

    Raises:
        ImportError: With a Polish message when neither the system nor the vendored copy works.
    """
    try:
        import networkx  # noqa: F401

        return
    except ImportError:
        pass
    if VENDOR_DIR.is_dir() and str(VENDOR_DIR) not in sys.path:
        sys.path.insert(0, str(VENDOR_DIR))
    try:
        import networkx  # noqa: F401
    except ImportError as exc:
        raise ImportError(
            "NetCascade wymaga biblioteki NetworkX. Zainstaluj wtyczkę skryptem "
            "scripts/install_plugin.py (dodaje kopię NetworkX do folderu vendor) albo "
            "uruchom w OSGeo4W Shell: python -m pip install networkx"
        ) from exc
