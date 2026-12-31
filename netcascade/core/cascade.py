"""Step 2 of the plugin: the failure simulation (shared step engine, two models).

Where it sits
-------------
``dock_widget._simulate`` → ``runner.simulate`` (builds a :class:`Scenario` from the panel)
→ :func:`run_cascade` (this module) → :class:`Result` → ``runner.state_layers`` (map),
``runner.save_outputs`` (files), ``charts`` (figures). The graph passed in is never changed
(the engine works on a copy). ``random_stations`` serves the button "Wylosuj".

Vocabulary
----------
Step 0 removes the initial failure (the selected stations and all their connections);
steps 1..n are secondary *waves* (capacity model only). The *supply rule* (checkbox
"reguła źródła") marks components without a ``source`` node (power plant or
boundary node) as cut off (``energized = False``); it only reports, it never removes nodes.
Nodes with no source in their component already *before* the failure are ``nosource`` and
are not a consequence of the failure (``unsupplied_before``). Without any source in the
graph the rule cannot be applied and every node counts as supplied. Whether the rule worked is
``Result.supply_status`` (:func:`supply_rule_status`): ``active``, ``off`` (checkbox unticked) or
``no_sources``; when it is not ``active`` nobody is counted as cut and the result is only the split
into components – the panel log, ``run_metadata.json`` and the summary chart say so.

State codes of a node (:func:`node_state_code`, field ``state`` of *Awaria – stan węzłów*):
``initial`` (switched off by the user), ``cut`` (cut off from every source by this failure),
``nosource`` (no source already before), ``ok`` (still supplied).

Modes
-----
``topological``
    Structural model: no propagation, one step. Remove the
    selected nodes, split the network into connected components, apply the supply rule.
``capacity``
    Overload cascade after Motter and Lai (2002) on **connections**.
    Load of a connection = number of shortest paths of the *flow* that use it
    (edge betweenness, unnormalized). The flow is chosen by the network profile:
    from every source to every station that is not a source, between all
    stations, or between all node pairs (original model). The power flow follows
    the direction of Albert et al. (2004) (shortest paths from all
    generating substations to all other reachable substations, counted on the
    transmission substations); differences: the load is counted on connections,
    and other sources are not destinations. Capacity
    ``C = (1 + alpha) * L(0)`` with ``L(0)`` from the intact network. After each
    wave loads are recomputed; a connection with ``L > C`` is overloaded and in
    the next wave it is either

    * ``remove`` – switched off for good (protection trips the line, Hines et al. 2010), or
    * ``degrade`` – kept, but its length for routing is multiplied by ``L / C``
      (Crucitti et al. 2004); the effect is reversible (load below capacity ->
      original length back), so the network can settle or oscillate.

    This is a shortest-path surrogate of flow, not a power flow or a traffic
    model (Hines et al. 2010).

Stop conditions: no new overloads (``remove``) / weights settled (``degrade``),
a repeated state (``degrade``: oscillation), step limit, collapse (no connections left).
The reason is ``Result.stop_reason`` (labels in ``ui_text.STOP_LABELS``).

Per-node state dict (``Result.node_state[node]``): ``failed`` (switched off),
``failed_step`` (0 = initial failure), ``energized`` (has a source after the last step),
``cut_step`` (first step in which it lost every source), ``unsupplied_before`` (no source
before the failure), ``component_id`` (0 = largest component after the failure).

Per-connection state dict (``Result.edge_state[(u, v)]``, key sorted by
:func:`netcascade.core.graph.edge_key`): ``failed``, ``failed_step`` (0 = with the failed
station, k = overload in wave k). Capacity model also: ``load_0`` (L(0)), ``capacity`` (C),
``zero_load`` (L(0) = 0), ``overload_step`` (first wave with L > C),
``ratio_steps`` (L/C after every wave, None once switched off), ``max_load_ratio``,
``load_end``, ``degrade_factor`` (``degrade`` only: current length multiplier).
:func:`zero_load_counts` counts the connections with L(0) = 0 of the network *before* the
failure, and how many of them went with the initial failure / by overload.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import networkx as nx

from netcascade.core.graph import EdgeKey, edge_key, source_nodes
from netcascade.core.metrics import Baseline, compute_metrics

MODE_TOPOLOGICAL = "topological"
MODE_CAPACITY = "capacity"
MODES = (MODE_TOPOLOGICAL, MODE_CAPACITY)

OVERLOAD_REMOVE = "remove"
OVERLOAD_DEGRADE = "degrade"
OVERLOAD_ACTIONS = (OVERLOAD_REMOVE, OVERLOAD_DEGRADE)

FLOW_SOURCES_TO_STATIONS = "sources_to_stations"
FLOW_STATIONS = "stations"
FLOW_ALL_PAIRS = "all_pairs"
FLOWS = (FLOW_SOURCES_TO_STATIONS, FLOW_STATIONS, FLOW_ALL_PAIRS)

STOP_NO_NEW_FAILURES = "no_new_failures"
STOP_MAX_STEPS = "max_steps"
STOP_COLLAPSE = "collapse"
STOP_OSCILLATION = "oscillation"

#: ``Result.supply_status``: the supply rule worked / the checkbox was off / no source in the graph
SUPPLY_ACTIVE = "active"
SUPPLY_OFF = "off"
SUPPLY_NO_SOURCES = "no_sources"

#: overload threshold: L > C * (1 + EPS) (float noise in shortest-path counts)
EPS = 1e-9

Progress = Callable[[float, str], None]


@dataclass
class Scenario:
    """Everything that defines one run (saved in run_metadata.json as ``scenario``).

    Set by the panel through ``runner.simulate``: ``mode``, ``initial_nodes``, ``alpha``,
    ``max_steps`` ("Limit fal"), ``supply_rule``, ``overload``, ``flow`` (from the profile) and
    ``compute_efficiency`` (off above 3000 nodes). Left at defaults by the panel:
    ``initial_edges`` (switch off single connections, used in tests), ``sample_k`` (estimate
    the all-pairs loads from k origins), ``seed`` (for that sample) and ``weight`` (edge
    attribute used as distance: ``weight`` = metres; ``None``/``"hop"`` = count hops).
    """

    mode: str = MODE_TOPOLOGICAL
    initial_nodes: list[str] = field(default_factory=list)
    initial_edges: list[EdgeKey] = field(default_factory=list)
    alpha: float = 0.2
    max_steps: int = 50
    supply_rule: bool = True
    overload: str = OVERLOAD_REMOVE
    flow: str = FLOW_ALL_PAIRS
    sample_k: int | None = None
    seed: int = 42
    weight: str | None = "weight"
    compute_efficiency: bool = True

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly copy."""
        return {
            "mode": self.mode,
            "initial_nodes": list(self.initial_nodes),
            "initial_edges": [list(e) for e in self.initial_edges],
            "alpha": self.alpha,
            "max_steps": self.max_steps,
            "supply_rule": self.supply_rule,
            "overload": self.overload,
            "flow": self.flow,
            "sample_k": self.sample_k,
            "seed": self.seed,
            "weight": self.weight,
            "compute_efficiency": self.compute_efficiency,
        }


@dataclass
class Step:
    """One cascade step.

    ``failed_edges`` are connections switched off in this step (initial failure,
    ``remove``); ``overloaded_edges`` are connections with ``L > C`` after this
    step (capacity mode) – in ``remove`` they fail in the next step, in
    ``degrade`` they are lengthened in the next step.
    """

    step: int
    failed_nodes: list[str]
    failed_edges: list[EdgeKey]
    cut_nodes: list[str]
    metrics: dict[str, float]
    overloaded_edges: list[EdgeKey] = field(default_factory=list)


@dataclass
class Result:
    """Full record of one run."""

    scenario: Scenario
    steps: list[Step]
    node_state: dict[str, dict[str, Any]]
    edge_state: dict[EdgeKey, dict[str, Any]]
    baseline: Baseline
    stop_reason: str
    approximate: bool = False
    timestamp: str = ""
    #: ``active`` / ``off`` / ``no_sources`` (:func:`supply_rule_status`)
    supply_status: str = SUPPLY_ACTIVE

    @property
    def n_steps(self) -> int:
        """Number of secondary waves (steps after step 0)."""
        return len(self.steps) - 1

    def final_metrics(self) -> dict[str, float]:
        """Metrics of the last step."""
        return dict(self.steps[-1].metrics)

    def steps_table(self) -> list[dict[str, Any]]:
        """One dict per step: ``step``, ``n_new_failed_nodes``, ``n_new_failed_edges`` + metrics."""
        return [
            {
                "step": s.step,
                "n_new_failed_nodes": len(s.failed_nodes),
                "n_new_failed_edges": len(s.failed_edges),
                "n_overloaded_edges": len(s.overloaded_edges),
                **s.metrics,
            }
            for s in self.steps
        ]


def node_state_code(st: dict[str, Any]) -> str:
    """Map a node state dict to ``ok`` / ``initial`` / ``cut`` / ``nosource``.

    ``initial`` = switched off by the user (the initial failure). Nodes fail only there:
    the capacity cascade switches off *connections*, never nodes.
    ``nosource`` marks nodes that had no source in their component *before* the
    failure (isolated network fragments); they are never counted as cut by the failure.
    ``cut`` = cut off from every source by this failure; ``ok`` = still supplied.
    """
    if st.get("failed"):
        return "initial"
    if st.get("unsupplied_before"):
        return "nosource"
    return "cut" if st.get("energized") is False else "ok"


def node_state_at(st: dict[str, Any], step: int) -> str:
    """State code of a node after wave ``step`` (cut-offs are monotonic in every mode)."""
    code = node_state_code(st)
    if code == "cut" and st.get("cut_step") is not None and st["cut_step"] > step:
        return "ok"
    return code


def supply_rule_status(graph: nx.Graph, supply_rule: bool) -> str:
    """Tell whether the supply rule can count anybody as cut.

    ``off`` – the checkbox "reguła źródła" is unticked; ``no_sources`` – the graph has no
    ``source`` node, so the rule cannot be applied; ``active`` – otherwise. Only with ``active``
    a node can be cut off; else the result is the split into connected components alone.
    """
    if not supply_rule:
        return SUPPLY_OFF
    return SUPPLY_ACTIVE if source_nodes(graph) else SUPPLY_NO_SOURCES


def zero_load_counts(result: Result) -> dict[str, int]:
    """Count the connections with L(0) = 0 in the network before the failure.

    ``connections`` – all connections of the network before the failure; ``zero_load`` – those
    of them with L(0) = 0 (no flow path before the failure, capacity 0);
    ``zero_load_initial`` – of these, switched off together with the initial failure (step 0);
    ``zero_load_off`` – switched off by overload in waves ≥ 1 (= metric ``n_zero_load_off``).
    ``zero_load`` describes the network before the failure, so it is the same for every failure
    of the same network (45 of 341 in the zachodniopomorskie data); the log of the panel used to
    print ``zero_load − zero_load_initial`` (43 for Dunowo), which is not a number of the intact
    network. Capacity model only (the topological model has no L(0): its counts are 0).
    """
    zero = [st for st in result.edge_state.values() if st.get("zero_load")]
    return {
        "connections": len(result.edge_state),
        "zero_load": len(zero),
        "zero_load_initial": sum(1 for st in zero if st.get("failed_step") == 0),
        "zero_load_off": sum(1 for st in zero if (st.get("failed_step") or 0) >= 1),
    }


def compute_energized(graph: nx.Graph, supply_rule: bool) -> dict[str, bool]:
    """Apply the supply rule: a component without a source node is cut off.

    With ``supply_rule=False`` or when the graph has no sources at all, every
    node counts as energized (the rule cannot be applied).
    """
    sources = source_nodes(graph)
    if not supply_rule or not sources:
        return dict.fromkeys(graph.nodes, True)
    out: dict[str, bool] = {}
    for comp in nx.connected_components(graph):
        ok = any(n in sources for n in comp)
        for n in comp:
            out[n] = ok
    return out


def flow_endpoints(graph: nx.Graph, flow: str) -> tuple[set[str], set[str]] | None:
    """Return ``(origins, destinations)`` of the flow, ``None`` for all node pairs.

    ``sources_to_stations``: every source (power plant, boundary node, city) sends to
    every station that is not a source (direction as in Albert et al. 2004, which counts paths from
    generators to all other reachable substations on the transmission nodes). ``stations``: every
    station with every other station. Junctions only carry the flow.

    Raises:
        ValueError: When the chosen flow has no origins or destinations in the graph.
    """
    if flow == FLOW_ALL_PAIRS:
        return None
    if flow not in FLOWS:
        raise ValueError(f"Nieznany przepływ: {flow}")
    stations = {n for n, d in graph.nodes(data=True) if d.get("kind") == "station"}
    if flow == FLOW_STATIONS:
        if len(stations) < 2:
            raise ValueError("Przepływ między stacjami wymaga co najmniej dwóch stacji.")
        return stations, stations
    sources = source_nodes(graph)
    targets = stations - sources
    if not sources or not targets:
        raise ValueError(
            "Przepływ od źródeł do stacji wymaga źródeł (elektrownie, węzły graniczne) i stacji."
        )
    return sources, targets


def edge_loads(
    graph: nx.Graph,
    weight: str | None,
    endpoints: tuple[set[str], set[str]] | None,
    sample_k: int | None = None,
    seed: int = 42,
) -> dict[EdgeKey, float]:
    """Load of every connection: how many shortest paths of the flow use it.

    Unnormalized edge betweenness; with several equally short paths each gets an
    equal share. ``endpoints=None`` = all node pairs (optionally sampled with ``k``
    origins); otherwise only paths from origins to destinations.
    """
    if graph.number_of_edges() == 0:
        return {}
    if endpoints is None:
        n = graph.number_of_nodes()
        k = sample_k if sample_k is not None and sample_k < n else None
        raw = nx.edge_betweenness_centrality(graph, k=k, normalized=False, weight=weight, seed=seed)
    else:
        src = [s for s in endpoints[0] if s in graph]
        dst = [t for t in endpoints[1] if t in graph]
        raw = nx.edge_betweenness_centrality_subset(
            graph, src, dst, normalized=False, weight=weight
        )
    return {edge_key(u, v): float(b) for (u, v), b in raw.items()}


#: seconds per (flow origin x graph element) of one load computation: NetworkX on the Mazowsze
#: roads after the junction merge (3 360 stations as origins, 3 360 nodes + 4 484 connections):
#: 42 s on a test machine, i.e. 1.6e-6; a rough guide only
SECONDS_PER_ORIGIN_ELEMENT = 1.6e-6


def wave_seconds(graph: nx.Graph, flow: str) -> tuple[int, float]:
    """Return the number of flow origins and a rough time [s] of one capacity-model wave.

    One wave runs one shortest-path search from every origin, so the time grows with
    origins x (nodes + connections): a road network, where every node of the layer is a
    station, takes tens of seconds per wave.

    Raises:
        ValueError: As :func:`flow_endpoints`, when the flow has no origins or destinations.
    """
    endpoints = flow_endpoints(graph, flow)
    n_origins = graph.number_of_nodes() if endpoints is None else len(endpoints[0])
    size = graph.number_of_nodes() + graph.number_of_edges()
    return n_origins, n_origins * size * SECONDS_PER_ORIGIN_ELEMENT


def flow_efficiency(
    graph: nx.Graph, weight: str | None, endpoints: tuple[set[str], set[str]] | None
) -> float:
    """Mean ``1 / d`` over the flow pairs (unreachable pairs count as 0) [Latora i Marchiori 2001].

    Pairs are taken from the given endpoints even if some nodes are gone, so the
    value of a damaged network is comparable with the intact one.
    """
    if endpoints is None:
        origins = targets = set(graph.nodes)
    else:
        origins, targets = endpoints
    total, pairs = 0.0, 0
    for s in origins:
        dist = nx.single_source_dijkstra_path_length(graph, s, weight=weight) if s in graph else {}
        for t in targets:
            if t == s:
                continue
            pairs += 1
            d = dist.get(t)
            if d:
                total += 1.0 / d
    return total / pairs if pairs else 0.0


def _ratio(load: float, cap: float) -> float:
    if cap > 0:
        return load / cap
    return math.inf if load > 0 else 0.0


def run_cascade(graph: nx.Graph, scenario: Scenario, progress: Progress | None = None) -> Result:
    """Run one cascade on a copy of ``graph``.

    Order of work: baseline of the intact network (``metrics.Baseline``) → who has a source
    before the failure (``nosource``) → capacity model only: loads L(0), capacities C,
    flow efficiency of the intact network → step 0: remove the initial failure, record →
    capacity model only: waves until a stop condition → component ids, final edge fields.

    Args:
        graph: Intact graph from :func:`netcascade.core.builder.build_network`.
        scenario: The initial failure and the settings of the model.
        progress: ``progress(fraction, message)`` for a progress bar.

    Returns:
        The :class:`Result` with the failed graph, the steps and the metrics.
    """
    if scenario.mode not in MODES:
        raise ValueError(f"Nieznany tryb: {scenario.mode}")
    if scenario.overload not in OVERLOAD_ACTIONS:
        raise ValueError(f"Nieznane działanie przy przeciążeniu: {scenario.overload}")
    capacity_mode = scenario.mode == MODE_CAPACITY
    degrade = capacity_mode and scenario.overload == OVERLOAD_DEGRADE
    g = graph.copy()
    baseline = Baseline.from_graph(g, scenario.compute_efficiency)
    weight = scenario.weight if scenario.weight not in (None, "hop") else None

    energized_before = compute_energized(g, scenario.supply_rule)
    node_state: dict[str, dict[str, Any]] = {
        n: {
            "failed": False,
            "failed_step": None,
            "energized": True,
            "cut_step": None,
            "unsupplied_before": not energized_before[n],
        }
        for n in g.nodes
    }
    edge_state: dict[EdgeKey, dict[str, Any]] = {
        edge_key(u, v): {"failed": False, "failed_step": None} for u, v in g.edges
    }

    endpoints = flow_endpoints(g, scenario.flow) if capacity_mode else None
    capacity: dict[EdgeKey, float] = {}
    load_now: dict[EdgeKey, float] = {}
    #: degrade: routing length multiplier of every connection (inf = unusable this wave)
    factor: dict[EdgeKey, float] = {}
    ratio_steps: dict[EdgeKey, list[float | None]] = {k: [] for k in edge_state}
    eff0 = 0.0
    approximate = False
    if capacity_mode:
        load0 = edge_loads(g, weight, endpoints, scenario.sample_k, scenario.seed)
        approximate = (
            endpoints is None
            and scenario.sample_k is not None
            and scenario.sample_k < g.number_of_nodes()
        )
        for key in edge_state:
            l0 = load0.get(key, 0.0)
            capacity[key] = (1.0 + scenario.alpha) * l0
            # L(0) = 0 (no flow path before the failure, e.g. a reserve line): C = 0, so any
            # rerouted path overloads it. Kept as in the original model and flagged.
            edge_state[key].update(load_0=l0, capacity=capacity[key], zero_load=l0 == 0.0)
        factor = dict.fromkeys(edge_state, 1.0)
        if scenario.compute_efficiency:
            eff0 = flow_efficiency(g, weight, endpoints)

    failed_nodes: set[str] = set()
    failed_edges: set[EdgeKey] = set()
    lost_km = 0.0
    steps: list[Step] = []

    def remove(nodes: set[str], edges: set[EdgeKey], step: int) -> None:
        """Switch off connections and nodes (with all their connections) in ``step``."""
        nonlocal lost_km
        for key in sorted(edges):
            if g.has_edge(*key):
                lost_km += g.edges[key].get("length_m_sum", 0.0) / 1000.0
                g.remove_edge(*key)
                failed_edges.add(key)
                edge_state[key].update(failed=True, failed_step=step)
        for n in sorted(nodes):
            if n in g:
                for nb in list(g.neighbors(n)):
                    key = edge_key(n, nb)
                    lost_km += g.edges[key].get("length_m_sum", 0.0) / 1000.0
                    failed_edges.add(key)
                    edge_state[key].update(failed=True, failed_step=step)
                g.remove_node(n)
                failed_nodes.add(n)
                node_state[n].update(failed=True, failed_step=step, energized=False)

    def routing_graph() -> nx.Graph:
        """Return the remaining graph with degraded lengths (``degrade``) in attribute ``_w``."""
        if not degrade:
            return g
        h = g.copy()
        for u, v, d in list(h.edges(data=True)):
            f = factor[edge_key(u, v)]
            if math.isinf(f):
                h.remove_edge(u, v)
            else:
                d["_w"] = (d.get(weight, 1.0) if weight else 1.0) * f
        return h

    route_w = "_w" if degrade else weight

    def update_loads() -> nx.Graph:
        """Recompute the load of every connection on the current (possibly degraded) network."""
        nonlocal load_now
        h = routing_graph()
        load_now = edge_loads(h, route_w, endpoints, scenario.sample_k, scenario.seed)
        return h

    def record(step: int, new_nodes: set[str], new_edges: set[EdgeKey], h: nx.Graph | None) -> Step:
        """Apply the supply rule, compute the metrics and the overloads, and store the step."""
        energized = compute_energized(g, scenario.supply_rule)
        cut = []
        for n, ok in energized.items():
            node_state[n]["energized"] = ok
            if not ok:
                cut.append(n)
                if node_state[n]["cut_step"] is None:
                    node_state[n]["cut_step"] = step
        metrics = compute_metrics(
            g,
            baseline,
            set(failed_nodes),
            set(failed_edges),
            energized,
            lost_km,
            scenario.compute_efficiency,
            {n: not v for n, v in energized_before.items()},
        )
        overloaded: list[EdgeKey] = []
        if capacity_mode:
            ratios = []
            for key in edge_state:
                if not g.has_edge(*key):
                    ratio_steps[key].append(None)
                    continue
                r = _ratio(load_now.get(key, 0.0), capacity[key])
                ratio_steps[key].append(r)
                ratios.append(r)
                if r > 1.0 + EPS:
                    overloaded.append(key)
                    if edge_state[key].get("overload_step") is None:
                        edge_state[key]["overload_step"] = step
            finite = [r for r in ratios if not math.isinf(r)]
            metrics["max_load_ratio"] = max(finite) if finite else 0.0
            metrics["mean_load_ratio"] = sum(finite) / len(finite) if finite else 0.0
            metrics["n_overloaded"] = float(len(overloaded))
            metrics["n_zero_load_off"] = float(
                sum(
                    1
                    for k in failed_edges
                    if edge_state[k].get("zero_load") and (edge_state[k]["failed_step"] or 0) >= 1
                )
            )
            metrics["n_degraded"] = float(
                sum(1 for k, f in factor.items() if f > 1.0 and g.has_edge(*k))
            )
            if scenario.compute_efficiency and h is not None:
                eff = flow_efficiency(h, route_w, endpoints)
                metrics["flow_efficiency"] = eff
                metrics["flow_efficiency_rel"] = eff / eff0 if eff0 else 0.0
        s = Step(
            step, sorted(new_nodes), sorted(new_edges), sorted(cut), metrics, sorted(overloaded)
        )
        steps.append(s)
        return s

    # ---- step 0: the initial failure
    init_nodes = {n for n in scenario.initial_nodes if n in g}
    init_edges = {edge_key(*e) for e in scenario.initial_edges if g.has_edge(*e)}
    remove(init_nodes, init_edges, 0)
    h = update_loads() if capacity_mode else None
    last = record(0, init_nodes, init_edges, h)
    stop = STOP_NO_NEW_FAILURES
    seen: set[tuple] = set()
    if g.number_of_edges() == 0:
        stop = STOP_COLLAPSE
    elif capacity_mode:
        # ---- waves 1..max_steps (capacity model only; the topological model stops at step 0)
        for step in range(1, scenario.max_steps + 1):
            if progress:
                progress(step / scenario.max_steps, f"fala kaskady {step}")
            over = set(last.overloaded_edges)
            if degrade:
                # lengthen every overloaded connection L/C times (from its original length),
                # give the others their original length back; stop when nothing changes or
                # when the same set of lengthened connections comes back (oscillation)
                new_factor = {
                    k: (_ratio(load_now.get(k, 0.0), capacity[k]) if k in over else 1.0)
                    for k in factor
                }
                state = tuple(sorted((k, round(f, 6)) for k, f in new_factor.items() if f > 1.0))
                if all(
                    abs(new_factor[k] - factor[k]) <= 1e-6 * max(1.0, factor[k])
                    or (math.isinf(new_factor[k]) and math.isinf(factor[k]))
                    for k in factor
                ):
                    break
                if state in seen:
                    stop = STOP_OSCILLATION
                    break
                seen.add(state)
                factor = new_factor
                h = update_loads()
                last = record(step, set(), set(), h)
            else:
                # remove: the connections overloaded after the previous wave are switched off
                if not over:
                    break
                remove(set(), over, step)
                h = update_loads()
                last = record(step, set(), over, h)
                if g.number_of_edges() == 0:
                    stop = STOP_COLLAPSE
                    break
            if step == scenario.max_steps:
                stop = STOP_MAX_STEPS

    for cid, comp in enumerate(sorted(nx.connected_components(g), key=len, reverse=True)):
        for n in comp:
            node_state[n]["component_id"] = cid
    if capacity_mode:
        for key, st in edge_state.items():
            hist = ratio_steps[key]
            finite = [r for r in hist if r is not None]
            st.update(
                ratio_steps=hist,
                load_end=load_now.get(key, 0.0) if g.has_edge(*key) else None,
                max_load_ratio=max(finite) if finite else 0.0,
                degrade_factor=factor.get(key, 1.0) if degrade else None,
            )
    return Result(
        scenario=scenario,
        steps=steps,
        node_state=node_state,
        edge_state=edge_state,
        baseline=baseline,
        stop_reason=stop,
        approximate=approximate,
        timestamp=datetime.now().isoformat(timespec="seconds"),
        supply_status=supply_rule_status(graph, scenario.supply_rule),
    )


def random_stations(graph: nx.Graph, k: int, seed: int) -> tuple[list[str], int]:
    """Draw ``k`` random stations for the initial failure (seeded, uniform).

    Only nodes of kind ``station`` are drawn. Stations in fragments without any
    source before the failure (state ``nosource``) are left out: their failure
    cannot cut anything off. Without any source in the graph every station counts.

    Returns:
        Drawn node ids (sorted) and the size of the pool they were drawn from.
    """
    energized = compute_energized(graph, supply_rule=True)
    pool = sorted(
        n for n, d in graph.nodes(data=True) if d.get("kind") == "station" and energized[n]
    )
    picked = random.Random(seed).sample(pool, min(max(k, 0), len(pool)))
    return sorted(picked), len(pool)


def graph_hash(graph: nx.Graph) -> str:
    """Short SHA-256 fingerprint of the graph structure (for run metadata)."""
    payload = {
        "nodes": sorted((str(n), str(d.get("role"))) for n, d in graph.nodes(data=True)),
        "edges": sorted(
            (*edge_key(str(u), str(v)), round(float(d.get("length_m", 0.0)), 1))
            for u, v, d in graph.edges(data=True)
        ),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:12]
