"""Small graph helpers shared by the core: the canonical key of a connection and the source nodes.

The graph itself is built from line geometry by :func:`netcascade.core.builder.build_network`.
Parallel lines between the same node pair are one *connection*.
"""

from __future__ import annotations

import networkx as nx

ROLE_SOURCE = "source"

EdgeKey = tuple[str, str]


def edge_key(u: str, v: str) -> EdgeKey:
    """Return the canonical (sorted) key of a connection."""
    return (u, v) if u <= v else (v, u)


def source_nodes(graph: nx.Graph) -> set[str]:
    """Return ids of nodes with role ``source``."""
    return {n for n, d in graph.nodes(data=True) if d.get("role") == ROLE_SOURCE}
