"""
Capture model M: the set of provenance graphs a correct, lossless capture
system can emit. Written directly from axioms A1-A10 (docs/journal_extension/
02_formal_model.md), deliberately NOT by calling the rule engine, so that
Theorem 1 (M is a subset of W_H, a subset of W_B) and Theorem 4
(W_H == M) can be checked empirically by comparing two independent pieces
of code.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from src.graph_construction.schema import ProvenanceEdge, ProvenanceGraph

ROOTS = frozenset({"init", "proc_0", "1"})
_SEQ = re.compile(r"^(.*_)(\d+)$")

# A4: allowed (source type, target type) per operation.
TYPING: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "spawn": (frozenset({"process"}), frozenset({"process"})),
    "execute": (frozenset({"process"}), frozenset({"file"})),
    "read": (frozenset({"process"}), frozenset({"file"})),
    "write": (frozenset({"process"}), frozenset({"file"})),
    "delete": (frozenset({"process"}), frozenset({"file"})),
    "connect": (frozenset({"process"}), frozenset({"network", "socket"})),
}


def etype(e: ProvenanceEdge) -> str:
    return (e.edge_type.value if hasattr(e.edge_type, "value") else str(e.edge_type)).lower()


def ntype(graph: ProvenanceGraph, node_id: str) -> str | None:
    n = graph.nodes.get(node_id)
    if n is None:
        return None
    return (n.node_type.value if hasattr(n.node_type, "value") else str(n.node_type)).lower()


def seq(edge_id: str) -> tuple[str, int] | None:
    """sigma(e): (stream prefix, index) or None when the id carries no index."""
    m = _SEQ.match(edge_id)
    return (m.group(1), int(m.group(2))) if m else None


def signature(e: ProvenanceEdge) -> tuple:
    return (e.source_id, e.target_id, etype(e), e.timestamp)


def typing_ok(graph: ProvenanceGraph, lam: str, s: str, t: str) -> bool:
    allowed = TYPING.get(lam)
    if allowed is None:
        return False
    return ntype(graph, s) in allowed[0] and ntype(graph, t) in allowed[1]


@dataclass
class AxiomReport:
    failures: dict[str, int] = field(default_factory=dict)

    def fail(self, axiom: str) -> None:
        self.failures[axiom] = self.failures.get(axiom, 0) + 1

    @property
    def in_model(self) -> bool:
        return not self.failures


def check_capture_model(graph: ProvenanceGraph, roots: frozenset[str] = ROOTS,
                        lifetime: bool = False, lossless: bool = True,
                        unique_events: bool = True, order_tolerance: float = 0.0) -> AxiomReport:
    """Returns which axioms of M the graph violates (empty == G in M).
    lifetime=True also checks A11 (actor acts no later than its exit)."""
    rep = AxiomReport()
    if lifetime:
        for e in graph.edges:
            n = graph.nodes.get(e.source_id)
            ex = n.attributes.get("exit_ts") if n is not None else None
            if ex is not None and e.timestamp > ex + 1e-6:
                rep.fail("A11_lifetime")
    ids: set[str] = set()
    sigs: set[tuple] = set()
    parents: dict[str, int] = {}
    spawn_ts: dict[str, float] = {}

    for e in graph.edges:
        # A1 unique identifiers
        if e.edge_id in ids:
            rep.fail("A1_unique_id")
        ids.add(e.edge_id)
        # A2 unique events
        sg = signature(e)
        if unique_events and sg in sigs:
            rep.fail("A2_unique_event")
        sigs.add(sg)
        # A3 referential integrity
        if e.source_id not in graph.nodes or e.target_id not in graph.nodes:
            rep.fail("A3_referential")
            continue
        lam = etype(e)
        # A4 typing
        if not typing_ok(graph, lam, e.source_id, e.target_id):
            rep.fail("A4_typing")
        # A5 irreflexive
        if e.source_id == e.target_id:
            rep.fail("A5_irreflexive")
        # A6 valid clock
        if e.timestamp is None or not isinstance(e.timestamp, (int, float)) \
                or math.isnan(e.timestamp) or e.timestamp < 0:
            rep.fail("A6_clock")
        if lam == "spawn":
            parents[e.target_id] = parents.get(e.target_id, 0) + 1
            spawn_ts[e.target_id] = e.timestamp

    # A7 every non-root process is created exactly once; roots never
    for nid in graph.nodes:
        if ntype(graph, nid) != "process":
            continue
        c = parents.get(nid, 0)
        if (nid in roots and c != 0) or (nid not in roots and c != 1):
            rep.fail("A7_unique_creation")

    # A9 happens-before: a process acts only after it is created
    for e in graph.edges:
        st = spawn_ts.get(e.source_id)
        if st is not None and e.timestamp is not None and e.timestamp < st:
            rep.fail("A9_happens_before")

    # A8 lossless streams, A10 stream order == time order
    streams: dict[str, list[tuple[int, float]]] = {}
    for e in graph.edges:
        s = seq(e.edge_id)
        if s is not None:
            streams.setdefault(s[0], []).append((s[1], e.timestamp))
    for evs in streams.values():
        evs.sort()
        idx = [k for k, _ in evs]
        if lossless and idx[-1] - idx[0] + 1 != len(set(idx)):
            rep.fail("A8_lossless_stream")
        for (_, t1), (_, t2) in zip(evs, evs[1:]):
            if t1 > t2 + order_tolerance:
                rep.fail("A10_stream_order")
    return rep


def in_capture_model(graph: ProvenanceGraph) -> bool:
    return check_capture_model(graph).in_model
