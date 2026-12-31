"""Centrality measures of the network nodes: betweenness, closeness, degree.

Where it is used
----------------
* after "Zbuduj sieć" and after every OSM check: ``runner.annotate_centrality`` computes the
  measures on the intact network and stores ``bc``, ``closeness`` on the nodes – the reference
  values for the comparison before/after a failure;
* after a failure: ``runner.failure_centrality`` computes them again on the network without
  the switched-off nodes (fields ``bc_after``/``cc_after`` and the layers *Awaria –
  betweenness / closeness stacji zasilanych*, the charts "przed i po").

- **betweenness** (pośrednictwo): share of shortest paths between all pairs of nodes that
  pass through the node; normalised, shortest paths weighted by line length (spatial network,
  Barthélemy 2011; Latora and Marchiori 2001), computed separately for every connected
  component (NetworkX).
- **closeness** (bliskość): how close the node is to the rest of the network – inverse of
  the mean shortest-path length (length-weighted) to the nodes it can reach, multiplied by
  the share of the network it can reach (Wasserman–Faust). A node in a small cut-off
  fragment is "close" to its few neighbours but reaches almost nothing, so it scores low.
  Unit: 1/km when the edge weight is the length in metres (0.01 ≈ 100 km on average).
- **degree** (stopień): number of connections of the node.

After a failure the network splits. Betweenness normalised inside each small piece would
blow up (the middle node of a 5-node fragment gets 0.67), so ``norm_size`` lets the caller
normalise by the size of the node's component **before** the failure: values before and
after are then shares of the same set of node pairs and can be compared. Closeness uses
``reference_size`` (default: number of nodes of ``graph``; after a failure: of the intact
network) for the "share of the network reached" factor.

For large graphs (``> exact_limit`` nodes) betweenness is estimated from ``k`` sampled
source nodes (fixed seed, so repeatable) and closeness is skipped; ``approximate`` says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx

EXACT_LIMIT = 3000
SAMPLE_K = 200


@dataclass
class Centrality:
    """Per-node measures plus how they were computed.

    ``betweenness`` / ``closeness`` / ``degree``: node id → value. ``closeness`` is empty for
    large networks (``approximate``). ``weight``: edge attribute used as distance.
    """

    betweenness: dict = field(default_factory=dict)
    closeness: dict = field(default_factory=dict)
    degree: dict = field(default_factory=dict)
    approximate: bool = False
    weight: str | None = "weight"


def compute_centrality(
    graph: nx.Graph,
    weight: str | None = "weight",
    exact_limit: int = EXACT_LIMIT,
    sample_k: int = SAMPLE_K,
    seed: int = 42,
    norm_size: dict | None = None,
    reference_size: int | None = None,
) -> Centrality:
    """Compute betweenness, closeness and degree of every node of ``graph``.

    Each connected component is computed on its own (NetworkX on the subgraph); components
    with fewer than 3 nodes have betweenness 0 by definition (no node can lie between two
    others). Betweenness is first computed unnormalised (number of shortest paths through
    the node, shared equally between equally short routes) and then divided by the number
    of node pairs ``(size-1)(size-2)/2`` of the component (or of ``norm_size``).

    ``norm_size`` maps a node to the number of nodes used for normalisation (default:
    the size of its connected component in ``graph``).
    """
    out = Centrality(weight=weight)
    out.degree = {n: graph.degree(n) for n in graph.nodes}
    ref = reference_size or graph.number_of_nodes()
    big = graph.number_of_nodes() > exact_limit
    out.approximate = big
    for comp in nx.connected_components(graph):
        sub = graph.subgraph(comp)
        n = len(comp)
        if n < 3:
            out.betweenness.update(dict.fromkeys(comp, 0.0))
            out.closeness.update(_closeness_small(sub, weight, ref))
            continue
        k = min(n, sample_k) if big and n > sample_k else None
        raw = nx.betweenness_centrality(sub, k=k, weight=weight, normalized=False, seed=seed)
        for node, v in raw.items():
            size = norm_size.get(node, n) if norm_size else n
            pairs = (size - 1) * (size - 2) / 2.0
            out.betweenness[node] = float(v) / pairs if pairs > 0 else 0.0
        if not big:
            unit = 1000.0 if weight else 1.0  # metres -> 1/km
            for node, c in nx.closeness_centrality(sub, distance=weight).items():
                out.closeness[node] = unit * c * (n - 1) / (ref - 1) if ref > 1 else 0.0
    return out


def _closeness_small(sub: nx.Graph, weight: str | None, ref: int) -> dict:
    """Compute closeness in a 1- or 2-node component (scaled the same way as the rest)."""
    if sub.number_of_nodes() == 1 or ref <= 1:
        return dict.fromkeys(sub.nodes, 0.0)
    u, v = list(sub.nodes)
    d = sub.edges[u, v].get(weight, 1.0) if weight else 1.0
    unit = 1000.0 if weight else 1.0
    c = unit * (1.0 / d if d > 0 else 0.0) * 1 / (ref - 1)
    return {u: c, v: c}
