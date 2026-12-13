"""
Primitive tampering edits (Definition 4). Every edit is applied to a DEEP
copy of the graph; the input is never mutated (unlike the shallow copy in
src/detection/poisoning_injection.inject_poisoning).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Union

from src.graph_construction.schema import EdgeType, ProvenanceEdge, ProvenanceGraph


@dataclass(frozen=True)
class Delete:
    edge_id: str


@dataclass(frozen=True)
class Insert:
    edge_id: str
    source_id: str
    target_id: str
    edge_type: str
    timestamp: float


@dataclass(frozen=True)
class Retime:
    edge_id: str
    timestamp: float


@dataclass(frozen=True)
class Reattribute:
    edge_id: str
    source_id: str


@dataclass(frozen=True)
class Rename:
    edge_id: str
    new_edge_id: str


@dataclass(frozen=True)
class RemoveNode:
    node_id: str


Edit = Union[Delete, Insert, Retime, Reattribute, Rename, RemoveNode]

# Capability classes (threat model, Section 3 of 01_framing_threat_model.md)
CAPABILITY = {
    Delete: "C1",
    Insert: "C2",
    Retime: "C3",
    Reattribute: "C3",
    Rename: "C3",
    RemoveNode: "C4",
}


def deep_copy(graph: ProvenanceGraph) -> ProvenanceGraph:
    return ProvenanceGraph(
        nodes={k: copy.deepcopy(v) for k, v in graph.nodes.items()},
        edges=[copy.deepcopy(e) for e in graph.edges],
    )


def apply_edits(graph: ProvenanceGraph, edits: list[Edit], in_place: bool = False) -> ProvenanceGraph:
    """Applies edits in order. Edge ids are looked up by their CURRENT id
    (the first live edge carrying it), so renames compose sequentially."""
    g = graph if in_place else deep_copy(graph)
    by_id: dict[str, list[ProvenanceEdge]] = {}
    for e in g.edges:
        by_id.setdefault(e.edge_id, []).append(e)
    dropped: set[int] = set()

    def find(eid: str) -> ProvenanceEdge:
        lst = by_id.get(eid)
        if not lst:
            raise KeyError(eid)
        return lst[0]

    def unlink(e: ProvenanceEdge) -> None:
        by_id[e.edge_id].remove(e)

    for ed in edits:
        if isinstance(ed, Delete):
            e = find(ed.edge_id)
            unlink(e)
            dropped.add(id(e))
        elif isinstance(ed, Insert):
            # appended at the end of the log (bypasses add_edge's ref check on
            # purpose: a forged record may reference a non-existent node)
            e = ProvenanceEdge(
                ed.edge_id, ed.source_id, ed.target_id,
                EdgeType(ed.edge_type), ed.timestamp,
            )
            g.edges.append(e)
            by_id.setdefault(e.edge_id, []).append(e)
        elif isinstance(ed, Retime):
            find(ed.edge_id).timestamp = ed.timestamp
        elif isinstance(ed, Reattribute):
            find(ed.edge_id).source_id = ed.source_id
        elif isinstance(ed, Rename):
            e = find(ed.edge_id)
            unlink(e)
            e.edge_id = ed.new_edge_id
            by_id.setdefault(e.edge_id, []).append(e)
        elif isinstance(ed, RemoveNode):
            g.nodes.pop(ed.node_id, None)
        else:
            raise TypeError(ed)
    if dropped:
        g.edges = [e for e in g.edges if id(e) not in dropped]
    return g


def capability_of(edits: list[Edit]) -> str:
    """Least capability class that can perform the edit list."""
    return max((CAPABILITY[type(e)] for e in edits), default="C0")


def canonicalize(graph: ProvenanceGraph) -> ProvenanceGraph:
    """Restores canonical log order (sequence index, then original position).
    An attacker who writes forged records into the stored log puts them at
    their sequence position; apply_edits appends inserts, which would leave a
    log-order tell that no careful attacker would leave."""
    import re

    pat = re.compile(r"^(.*_)(\d+)$")
    rank: dict[str, int] = {}
    for e in graph.edges:
        m = pat.match(e.edge_id)
        if m and m.group(1) not in rank:
            rank[m.group(1)] = len(rank)

    def key(item):
        # stream order of first appearance, then index: a no-op on clean logs
        i, e = item
        m = pat.match(e.edge_id)
        if not m:
            return (len(rank), 0, i)
        return (rank[m.group(1)], int(m.group(2)), i)

    graph.edges = [e for _, e in sorted(enumerate(graph.edges), key=key)]
    return graph
