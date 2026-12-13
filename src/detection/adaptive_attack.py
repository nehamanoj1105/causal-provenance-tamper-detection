"""
Adaptive (white-box, K2) tampering adversary.

The attacker knows every invariant the detector checks and pursues a GOAL
rather than a random edit budget. For each goal it constructs an edit plan
that repairs every invariant the goal edit would break (constructions of
Proposition 5 in docs/journal_extension/02_formal_model.md), using only the
edit primitives its capability class allows:

  C1  delete records                       (log wipers, `sed -i` on a log)
  C2  C1 + insert/forge records            (substitution)
  C3  C2 + modify fields of existing records (timestamps, actor, sequence id)
  C4  C3 + remove entities (nodes)

Goals
  G1 erase(e)            : make a recorded event disappear
  G2 erase_process(p)    : make a process and all its activity disappear
  G3 blame_shift(e, q)   : attribute event e to process q
  G4 retime(e, delta)    : move event e by delta seconds

Each plan is returned with its auxiliary cost (edits beyond the goal edit
itself). Whether it evades is NOT assumed: callers verify every plan with
the real rule engine.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from src.formal.detectability import Context, alternative_actors, predict, retime_window
from src.formal.edits import (
    Delete, Edit, Insert, Reattribute, Rename, RemoveNode, Retime, capability_of,
)
from src.formal.model import ROOTS, etype, ntype, seq
from src.graph_construction.schema import ProvenanceGraph


@dataclass
class Plan:
    goal: str
    strategy: str
    edits: list[Edit] = field(default_factory=list)
    aux_cost: int = 0          # edits beyond the goal edit(s)
    fabricated: int = 0        # forged records the plan had to invent
    feasible: bool = True      # False if the strategy found no valid repair

    @property
    def capability(self) -> str:
        return capability_of(self.edits)


# ---------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------

def _compaction(ctx: Context, pfx: str, removed: set[str], keep: str = "low") -> list[Rename]:
    """Order-preserving renumbering that makes stream `pfx` contiguous after
    the ids in `removed` are deleted. keep='low' preserves the minimum index
    (shifts the suffix down), keep='high' preserves the maximum (shifts the
    prefix up). Renames are emitted in a collision-free order."""
    lst = [(k, eid) for k, _, eid in ctx.stream.get(pfx, []) if eid not in removed]
    if not lst:
        return []
    full = ctx.stream[pfx]
    lo, hi = full[0][0], full[-1][0]
    n = len(lst)
    if keep == "low":
        targets = [lo + r for r in range(n)]
        order = range(n)
    else:
        targets = [hi - (n - 1) + r for r in range(n)]
        order = range(n - 1, -1, -1)
    out = []
    for r in order:
        k, eid = lst[r]
        if k != targets[r]:
            out.append(Rename(eid, f"{pfx}{targets[r]}"))
    return out


def _cheapest_compaction(ctx: Context, pfx: str, removed: set[str]) -> list[Rename]:
    a = _compaction(ctx, pfx, removed, "low")
    b = _compaction(ctx, pfx, removed, "high")
    return a if len(a) <= len(b) else b


def _benign_substitute(ctx: Context, e, rng: random.Random, exclude_actor: str | None,
                       tries: int = 200, same_kind: bool = True) -> Insert | None:
    """A forged record with e's id and timestamp that satisfies every
    invariant, i.e. a plausible benign event occupying e's slot."""
    g = ctx.graph
    files = [n for n in g.nodes if ntype(g, n) == "file"]
    # lifetime-aware (A11): never pick an actor that has already exited
    procs = [p for p in ctx.processes if p != exclude_actor
             and g.nodes[p].attributes.get("exit_ts", float("inf")) >= e.timestamp]
    if etype(e) == "spawn" and same_kind:
        cands = [(q, e.target_id, "spawn") for q in procs if q != e.target_id]
        rng.shuffle(cands)
    else:
        # mimicry: replay a (actor, object, operation) the actor already
        # performed shortly before -- the most plausible filler -- and only
        # fall back to a random read if no such record exists
        alive = set(procs)
        recent = [(x.source_id, x.target_id, etype(x)) for x in g.edges
                  if x.source_id in alive and etype(x) in ("read", "write")
                  and x.timestamp <= e.timestamp]
        recent = list(dict.fromkeys(reversed(recent)))[:50]
        rng.shuffle(recent)  # spread fillers over many recent benign pairs
        rnd = [(q, rng.choice(files), "read") for q in procs] if files else []
        rng.shuffle(rnd)
        cands = recent + rnd
    # predict() on G treats e's id as taken; evaluate the substitute
    # against G with e's slot considered free:
    sub = Context.of(_without(ctx.graph, e.edge_id))
    sub.lossless = ctx.lossless
    sub.unique_events = ctx.unique_events
    sub.order_tolerance = ctx.order_tolerance
    for q, t, lam in cands[:tries]:
        ins = Insert(e.edge_id, q, t, lam, e.timestamp)
        if not predict(sub, ins, hardened=True)[0]:
            return ins
    return None


def _without(graph: ProvenanceGraph, edge_id: str) -> ProvenanceGraph:
    return ProvenanceGraph(nodes=graph.nodes, edges=[x for x in graph.edges if x.edge_id != edge_id])


# ---------------------------------------------------------------------
# G1 erase(e)
# ---------------------------------------------------------------------

def erase_event(ctx: Context, edge_id: str, capability: str, rng: random.Random) -> Plan:
    e = ctx.edges[edge_id]
    if capability == "C1":
        return Plan("G1_erase", "delete_only", [Delete(edge_id)])

    if capability == "C2":
        sub = _benign_substitute(ctx, e, rng, exclude_actor=e.source_id)
        if sub is None:
            return Plan("G1_erase", "substitute", [Delete(edge_id)], feasible=False)
        return Plan("G1_erase", "substitute", [Delete(edge_id), sub], fabricated=1)

    # C3/C4: field modification available
    if etype(e) == "spawn":
        # hide the true parent by re-parenting the child (no fabrication)
        alts = alternative_actors(ctx, edge_id, hardened=True)
        if not alts:
            return Plan("G1_erase", "reparent", [Delete(edge_id)], feasible=False)
        return Plan("G1_erase", "reparent", [Reattribute(edge_id, rng.choice(alts))])
    edits: list[Edit] = [Delete(edge_id)]
    sq = seq(edge_id)
    if sq is not None:
        ren = _cheapest_compaction(ctx, sq[0], {edge_id})
        edits += ren
        return Plan("G1_erase", "delete_renumber", edits, aux_cost=len(ren))
    return Plan("G1_erase", "delete_renumber", edits)


# ---------------------------------------------------------------------
# G2 erase_process(p)
# ---------------------------------------------------------------------

def erase_process(ctx: Context, p: str, strategy: str, rng: random.Random) -> Plan:
    """strategy: 'renumber' (C4, no fabrication) or 'substitute' (C4, keeps
    every stream extent intact by forging benign events into vacated slots)."""
    g = ctx.graph
    parent_edge = next((e for e in g.edges if etype(e) == "spawn" and e.target_id == p), None)
    if parent_edge is None or p in ROOTS:
        return Plan("G2_erase_process", strategy, feasible=False)
    grand = parent_edge.source_id
    edits: list[Edit] = []
    aux = 0
    removed: list = []
    for e in g.edges:
        if e.source_id == p and etype(e) == "spawn":
            # orphan re-parenting: the kernel itself re-parents orphans, so a
            # child attributed to the grandparent is semantically plausible
            edits.append(Reattribute(e.edge_id, grand))
            aux += 1
        elif e.source_id == p or e.target_id == p:
            removed.append(e)
    edits += [Delete(e.edge_id) for e in removed]
    fabricated = 0
    if strategy == "renumber":
        rm = {e.edge_id for e in removed}
        for pfx in {seq(e.edge_id)[0] for e in removed if seq(e.edge_id)}:
            ren = _compaction(ctx, pfx, rm, "low")
            edits += ren
            aux += len(ren)
    else:
        for e in removed:
            if seq(e.edge_id) is None:
                continue
            sub = _benign_substitute(ctx, e, rng, exclude_actor=p, same_kind=False)
            if sub is None:
                return Plan("G2_erase_process", strategy, edits, aux, fabricated, feasible=False)
            edits.append(sub)
            fabricated += 1
            aux += 1
    edits.append(RemoveNode(p))
    return Plan("G2_erase_process", strategy, edits, aux_cost=aux, fabricated=fabricated)


# ---------------------------------------------------------------------
# G3 blame_shift(e, q)   and   G4 retime(e, delta)
# ---------------------------------------------------------------------

def blame_shift(ctx: Context, edge_id: str, q: str) -> Plan:
    return Plan("G3_blame_shift", "reattribute", [Reattribute(edge_id, q)])


def retime(ctx: Context, edge_id: str, delta: float, hardened: bool) -> Plan:
    """Moves e by delta; if that leaves the evasion window, clamps to the
    window edge (the adaptive attacker never knowingly breaks an invariant)."""
    e = ctx.edges[edge_id]
    lo, hi = retime_window(ctx, edge_id, hardened)
    want = e.timestamp + delta
    target = min(max(want, lo), hi)
    # a window edge can coincide with a neighbour carrying the same
    # (actor, object, op) signature (Thm 2, clause R2): step inside
    step = 0
    while predict(ctx, Retime(edge_id, target), hardened)[0] and step < 30:
        target = (target + e.timestamp) / 2
        step += 1
    return Plan("G4_retime", "clamp_to_window", [Retime(edge_id, target)],
                feasible=abs(target - want) < 1e-12)
