"""Network state metrics computed after every cascade step.

All metrics are plain functions of the remaining graph and the baseline of
the intact network. Efficiency follows [Latora i Marchiori 2001]; after
failures it is expressed relative to all *original* node pairs so that
removed nodes count as unreachable.

Where it is used: ``cascade.run_cascade`` calls :func:`compute_metrics` after every step;
the values are ``Step.metrics`` and ``Result.final_metrics()``. The panel shows
``n_nodes_cut``, ``n_components`` and ``S`` in the log and on the summary chart; all of them
go to ``run_metadata.json`` (``final_metrics``) and, in the capacity model, to ``waves.csv``.

Meaning of the keys (counts are floats so the dict is JSON-friendly):

* ``n_nodes_failed`` – nodes switched off (in v3 only the initial failure);
* ``n_nodes_cut`` – nodes cut off from every source **by this failure** (nodes without a
  source already before it are not counted); all kinds, not only stations;
* ``n_nodes_affected`` = failed + cut; ``frac_*`` = share of the intact network;
* ``n_edges_failed`` – connections switched off; ``lost_length_km`` – their length (all
  parallel lines);
* ``n_components`` – connected components left; ``lcc_size`` – nodes in the largest one;
  ``S`` = ``lcc_size`` / nodes of the intact network;
* ``efficiency_hop`` / ``efficiency_length`` – global efficiency (mean 1/d over all pairs,
  hops or metres) and ``*_rel`` = relative to the intact network. Skipped (NaN) for networks
  above 3000 nodes because it needs all shortest paths (``runner.simulate``);
* ``n_isolated`` – nodes with no connection left.
"""

from __future__ import annotations

from dataclasses import dataclass

import networkx as nx


@dataclass
class Baseline:
    """Reference values of the intact network."""

    n_nodes: int
    n_connections: int
    total_length_km: float
    efficiency_hop: float
    efficiency_length: float

    @classmethod
    def from_graph(cls, graph: nx.Graph, with_efficiency: bool = True) -> Baseline:
        """Compute the baseline from the intact graph (efficiency optional, it is O(n*m))."""
        total = sum(
            d.get("length_m_sum", d.get("length_m", 0.0)) for _, _, d in graph.edges(data=True)
        )
        return cls(
            n_nodes=graph.number_of_nodes(),
            n_connections=graph.number_of_edges(),
            total_length_km=total / 1000.0,
            efficiency_hop=global_efficiency(graph, None) if with_efficiency else float("nan"),
            efficiency_length=global_efficiency(graph, "length_m")
            if with_efficiency
            else float("nan"),
        )


def global_efficiency(graph: nx.Graph, weight: str | None = None) -> float:
    """Mean of ``1/d_ij`` over all node pairs; unreachable pairs contribute zero.

    Args:
        graph: The network.
        weight: Edge attribute used as distance (``None`` = number of hops).
    """
    n = graph.number_of_nodes()
    if n < 2:
        return 0.0
    total = 0.0
    paths = (
        nx.all_pairs_shortest_path_length(graph)
        if weight is None
        else nx.all_pairs_dijkstra_path_length(graph, weight=weight)
    )
    for _, dists in paths:
        total += sum(1.0 / d for d in dists.values() if d > 0)
    return total / (n * (n - 1))


def compute_metrics(
    graph: nx.Graph,
    baseline: Baseline,
    failed_nodes: set[str],
    failed_edges: set[tuple[str, str]],
    energized: dict[str, bool],
    lost_length_km: float,
    with_efficiency: bool = True,
    unsupplied_before: dict[str, bool] | None = None,
) -> dict[str, float]:
    """Return the metric dictionary for one cascade step.

    Keys: ``n_nodes_failed``, ``frac_nodes_failed``, ``n_nodes_cut``, ``frac_nodes_cut``,
    ``n_nodes_affected``, ``n_edges_failed``, ``frac_edges_failed``, ``lost_length_km``,
    ``n_components``, ``lcc_size``, ``S``, ``efficiency_hop``, ``efficiency_hop_rel``,
    ``efficiency_length``, ``efficiency_length_rel``, ``n_isolated``.
    """
    unsupplied_before = unsupplied_before or {}
    n0 = baseline.n_nodes
    n = graph.number_of_nodes()
    comps = sorted((len(c) for c in nx.connected_components(graph)), reverse=True) if n else []
    lcc = comps[0] if comps else 0
    n_cut = sum(1 for v in energized.values() if not v)
    # nodes with no source already before the failure are not a consequence of it
    n_cut -= sum(1 for n, v in energized.items() if not v and unsupplied_before.get(n, False))
    # scale efficiency to the original pair count (removed nodes = unreachable pairs)
    scale = (n * (n - 1)) / (n0 * (n0 - 1)) if n >= 2 and n0 >= 2 else 0.0
    # efficiency needs all-pairs shortest paths: O(n*m); optional for large networks
    e_hop = global_efficiency(graph, None) * scale if with_efficiency else float("nan")
    e_len = global_efficiency(graph, "length_m") * scale if with_efficiency else float("nan")
    return {
        "n_nodes_failed": float(len(failed_nodes)),
        "frac_nodes_failed": len(failed_nodes) / n0 if n0 else 0.0,
        "n_nodes_cut": float(n_cut),
        "frac_nodes_cut": n_cut / n0 if n0 else 0.0,
        "n_nodes_affected": float(len(failed_nodes) + n_cut),
        "n_edges_failed": float(len(failed_edges)),
        "frac_edges_failed": len(failed_edges) / baseline.n_connections
        if baseline.n_connections
        else 0.0,
        "lost_length_km": float(lost_length_km),
        "n_components": float(len(comps)),
        "lcc_size": float(lcc),
        "S": lcc / n0 if n0 else 0.0,
        "efficiency_hop": e_hop,
        "efficiency_hop_rel": e_hop / baseline.efficiency_hop if baseline.efficiency_hop else 0.0,
        "efficiency_length": e_len,
        "efficiency_length_rel": e_len / baseline.efficiency_length
        if baseline.efficiency_length
        else 0.0,
        "n_isolated": float(sum(1 for _, d in graph.degree() if d == 0)),
    }
