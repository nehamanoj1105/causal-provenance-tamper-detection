"""JSONL audit log <-> ProvenanceGraph."""

from __future__ import annotations

import json
from pathlib import Path

from src.graph_construction.schema import (
    EdgeType, NodeType, ProvenanceEdge, ProvenanceGraph, ProvenanceNode,
)

_NT = {"process": NodeType.PROCESS, "file": NodeType.FILE, "network": NodeType.NETWORK, "user": NodeType.USER}


def load_log(path: Path) -> ProvenanceGraph:
    """Ingests a (possibly tampered) log. Malformed lines are skipped, and
    references to unknown entities are kept, so the verifier sees them."""
    g = ProvenanceGraph()
    events = []
    with open(path) as f:
        for line in f:
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("kind") == "entity":
                attrs = {k: v for k, v in r.items() if k not in ("kind", "id", "type", "label")}
                g.nodes[r["id"]] = ProvenanceNode(r["id"], _NT.get(r["type"], NodeType.FILE),
                                                  r.get("label", ""), attrs)
            elif r.get("kind") == "event":
                events.append(r)
    for r in events:
        try:
            et = EdgeType(r["type"])
        except ValueError:
            continue
        g.edges.append(ProvenanceEdge(r["id"], r["subject"], r["object"], et, float(r["ts"]),
                                      {"seq": r.get("seq")}))
    return g


def write_log(graph: ProvenanceGraph, path: Path) -> None:
    """Serialises a graph back into the log format (used by the white-box tool),
    in canonical sequence order."""
    from src.formal.edits import canonicalize
    graph = canonicalize(ProvenanceGraph(nodes=graph.nodes, edges=list(graph.edges)))
    with open(path, "w") as f:
        for n in graph.nodes.values():
            rec = {"kind": "entity", "id": n.node_id, "type": n.node_type.value, "label": n.label}
            rec.update(n.attributes)
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        for e in graph.edges:
            k = e.edge_id.rsplit("_", 1)[-1]
            f.write(json.dumps({"kind": "event", "seq": int(k) if k.isdigit() else None,
                                "id": e.edge_id, "ts": e.timestamp, "type": e.edge_type.value,
                                "subject": e.source_id, "object": e.target_id}, sort_keys=True) + "\n")
