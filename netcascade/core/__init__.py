"""Pure-Python core of NetCascade: everything that can be computed without QGIS.

No QGIS and no GeoPandas imports here, so this package is testable with plain pytest
(``tests/test_builder.py``, ``test_core.py``, ``test_centrality.py``, ``test_osm_check.py``,
``test_synthetic.py``) and reusable outside the plugin. Modules, in the order the plugin uses
them:

* ``builder``   – step 1: network graph from lines and station points;
* ``profiles``  – kinds of network (power / road / other): defaults, OSM filters, flow;
* ``osm_check`` – step 1b: what is behind every dead end, according to OpenStreetMap;
* ``synthetic`` – fictional test network for the button "Wygeneruj dane syntetyczne";
* ``centrality``– betweenness, closeness, degree (reference before / values after a failure);
* ``cascade``   – step 2: failure simulation (topological and capacity model), random pick;
* ``metrics``   – network metrics after every step (cut nodes, components, S, efficiency);
* ``graph``     – tiny helpers: canonical connection key, source nodes.

The QGIS side (layers, styles, panel, files) lives one level up in ``netcascade/``.
"""
