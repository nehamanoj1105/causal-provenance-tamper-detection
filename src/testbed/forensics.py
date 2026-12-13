"""
Downstream task: causality-based attack investigation (backtracking, King &
Chen 2003; as used by SLEUTH/HOLMES-style investigation).

From a point of interest (POI) -- e.g. the endpoint a network IDS saw data
exfiltrated to -- walk information flow backwards in time and return every
entity that could have influenced it. Information-flow direction:
  read / execute : object -> subject      write / delete : subject -> object
  spawn          : parent -> child        connect        : both directions
"""

from __future__ import annotations

import heapq
from collections import defaultdict

from src.formal.model import etype
from src.graph_construction.schema import ProvenanceGraph


def _flows(graph: ProvenanceGraph):
    """Yields (src, dst, ts) information flows."""
    for e in graph.edges:
        lam = etype(e)
        if lam in ("read", "execute"):
            yield e.target_id, e.source_id, e.timestamp
        elif lam in ("write", "delete", "spawn"):
            yield e.source_id, e.target_id, e.timestamp
        elif lam == "connect":
            yield e.source_id, e.target_id, e.timestamp
            yield e.target_id, e.source_id, e.timestamp


def backtrack(graph: ProvenanceGraph, pois: set[str], horizon: float = float("inf")) -> set[str]:
    """Entities causally upstream of any POI (time-respecting)."""
    into = defaultdict(list)
    for s, d, ts in _flows(graph):
        into[d].append((ts, s))
    best: dict[str, float] = {}
    heap = []
    for p in pois:
        if p in graph.nodes or p in into:
            best[p] = horizon
            heapq.heappush(heap, (-horizon, p))
    while heap:
        negt, x = heapq.heappop(heap)
        t = -negt
        if best.get(x, -1) > t:
            continue
        for ts, s in into.get(x, ()):
            if ts <= t and ts > best.get(s, float("-inf")):
                best[s] = ts
                heapq.heappush(heap, (-ts, s))
    return set(best)


def attack_ground_truth(graph: ProvenanceGraph, dropper_suffix: str = "/dl/payload.sh"):
    """Identifies the attack processes of a testbed capture from the CLEAN
    log: the downloader that wrote the dropper, the process that executed it
    and all its descendants; plus the exfiltration endpoints (POIs)."""
    children = defaultdict(list)
    for e in graph.edges:
        if etype(e) == "spawn":
            children[e.source_id].append(e.target_id)
    dropper = {n for n, v in graph.nodes.items() if v.label.endswith(dropper_suffix)}
    roots = set()
    downloader = set()
    for e in graph.edges:
        if e.target_id in dropper and etype(e) == "execute":
            roots.add(e.source_id)
        if e.target_id in dropper and etype(e) == "write":
            downloader.add(e.source_id)
    attack = set(downloader)
    stack = list(roots)
    while stack:
        p = stack.pop()
        if p in attack:
            continue
        attack.add(p)
        stack.extend(children.get(p, ()))
    stage = {n for n, v in graph.nodes.items() if v.label.endswith("/tmp/.stage.tgz")}
    exfil_procs = {e.source_id for e in graph.edges if e.target_id in stage and etype(e) == "read"} & attack
    pois = {e.target_id for e in graph.edges
            if e.source_id in exfil_procs and etype(e) == "connect"}
    return {"attack_procs": attack, "dropper": dropper, "exfil_procs": exfil_procs,
            "pois": pois, "roots": roots, "downloader": downloader}


def poi_labels(graph: ProvenanceGraph, pois: set[str]) -> set[str]:
    return {graph.nodes[p].label for p in pois if p in graph.nodes}


def pois_by_label(graph: ProvenanceGraph, labels: set[str]) -> set[str]:
    """The analyst's external alert names an endpoint, not a graph id."""
    return {n for n, v in graph.nodes.items() if v.label in labels}


def investigate(graph: ProvenanceGraph, poi_label_set: set[str], gt: dict) -> dict:
    """Runs the investigation on a (possibly tampered) graph and scores it
    against the clean ground truth (by entity id, which tampering preserves
    unless the entity was removed)."""
    pois = pois_by_label(graph, poi_label_set)
    up = backtrack(graph, pois) if pois else set()
    procs = {n for n in up if n in graph.nodes and graph.nodes[n].node_type.value == "process"}
    att = gt["attack_procs"]
    rec = len(procs & att) / len(att) if att else float("nan")
    return {
        "poi_found": bool(pois),
        "attack_recall": rec,
        "root_cause_found": bool(gt["dropper"] & up) or bool(gt["downloader"] & up),
        "blamed_benign_actors": len({e.source_id for e in graph.edges
                                     if e.target_id in pois and e.source_id not in att}),
        "trace_procs": len(procs),
    }
