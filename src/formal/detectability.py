"""
Theorem 2 (exact single-edit detectability) as executable code.

For a graph G in the capture model M and one primitive edit, `predict`
returns whether the BASE engine (default_rule_engine) or the HARDENED
engine (hardened_rule_engine) raises at least one violation on the edited
graph, together with the clauses of the theorem that fire. It is written
from the theorem's conditions, never by running the rules; the test-suite
checks it against the real engine on thousands of random edits.

The module also exposes the evasion sets an adaptive (white-box) attacker
uses: the retiming window of an edge and the set of alternative actors an
edge can be re-attributed to without detection.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

from src.formal.edits import Delete, Edit, Insert, Reattribute, Retime
from src.formal.model import ROOTS, etype, ntype, seq, signature, typing_ok
from src.graph_construction.schema import ProvenanceGraph

_DIGITS = re.compile(r"(\d+)$")


@dataclass
class Context:
    """Pre-computed facts about G (assumed G in M)."""

    graph: ProvenanceGraph
    ids: set[str] = field(default_factory=set)
    sigs: set[tuple] = field(default_factory=set)
    spawn_pairs: set[tuple[str, str]] = field(default_factory=set)
    spawn_ts: dict[str, float] = field(default_factory=dict)
    first_act: dict[str, float] = field(default_factory=dict)  # F(x): min ts of edges out of x
    stream: dict[str, list[tuple[int, float, str]]] = field(default_factory=dict)
    per_src: dict[tuple[str, str], list[tuple[int, float, str]]] = field(default_factory=dict)
    edges: dict[str, object] = field(default_factory=dict)
    processes: list[str] = field(default_factory=list)
    # False when the capture's sequence numbers are not gap-free (A8 not
    # assumed, e.g. DARPA E3 Theia): clauses D1 and I9 are then dropped
    lossless: bool = True
    unique_events: bool = True   # False: clauses I6/R2/F4 (A2) dropped
    order_tolerance: float = 0.0  # epsilon-relaxed A10 for clause H2

    @classmethod
    def of(cls, graph: ProvenanceGraph) -> "Context":
        c = cls(graph)
        for e in graph.edges:
            c.edges[e.edge_id] = e
            c.ids.add(e.edge_id)
            c.sigs.add(signature(e))
            if etype(e) == "spawn":
                c.spawn_pairs.add((e.source_id, e.target_id))
                c.spawn_ts[e.target_id] = e.timestamp
            c.first_act[e.source_id] = min(c.first_act.get(e.source_id, e.timestamp), e.timestamp)
            s = seq(e.edge_id)
            if s is not None:
                c.stream.setdefault(s[0], []).append((s[1], e.timestamp, e.edge_id))
                c.per_src.setdefault((e.source_id, s[0]), []).append((s[1], e.timestamp, e.edge_id))
        for lst in list(c.stream.values()) + list(c.per_src.values()):
            lst.sort()
        c.processes = [n for n in graph.nodes if ntype(graph, n) == "process"]
        return c

    # -- helpers -------------------------------------------------------
    def extent(self, pfx: str) -> tuple[int, int] | None:
        lst = self.stream.get(pfx)
        return (lst[0][0], lst[-1][0]) if lst else None

    @staticmethod
    def neighbours(lst: list[tuple[int, float, str]], k: int, exclude: str | None = None):
        """(pred_ts, succ_ts) around index k in an index-sorted list."""
        keys = [x[0] for x in lst]
        i = bisect.bisect_left(keys, k)
        pred = succ = None
        j = i - 1
        while j >= 0 and lst[j][2] == exclude:
            j -= 1
        if j >= 0:
            pred = lst[j][1]
        j = i
        while j < len(lst) and (lst[j][2] == exclude or lst[j][0] == k):
            j += 1
        if j < len(lst):
            succ = lst[j][1]
        return pred, succ


def _mono_violation(lst, k, ts, exclude=None, tol: float = 0.0) -> bool:
    if not lst:
        return False
    pred, succ = Context.neighbours(lst, k, exclude)
    return (pred is not None and pred > ts + tol) or (succ is not None and succ + tol < ts)


def predict(ctx: Context, edit: Edit, hardened: bool = False) -> tuple[bool, list[str]]:
    """Theorem 2: is `edit` applied to G (in M) detected? Returns (detected, clauses)."""
    g = ctx.graph
    why: list[str] = []

    if isinstance(edit, Delete):
        e = ctx.edges[edit.edge_id]
        s = seq(e.edge_id)
        if s is not None and ctx.lossless:
            lo, hi = ctx.extent(s[0])
            if lo < s[1] < hi:
                why.append("D1_interior_gap")
        if etype(e) == "spawn":
            c = e.target_id
            if c in g.nodes and ntype(g, c) == "process" and c not in ROOTS:
                if hardened or _DIGITS.search(c):
                    why.append("D2_uncreated_process")
        return bool(why), why

    if isinstance(edit, Insert):
        lam, s_, t_, ts = edit.edge_type, edit.source_id, edit.target_id, edit.timestamp
        if edit.edge_id in ctx.ids:
            why.append("I1_id_collision")
        if s_ not in g.nodes or t_ not in g.nodes:
            why.append("I2_dangling")
        elif not typing_ok(g, lam, s_, t_):
            why.append("I3_typing")
        if s_ == t_:
            why.append("I4_self_loop")
        if ts < 0:
            why.append("I5_clock")
        if ctx.unique_events and (s_, t_, lam, ts) in ctx.sigs:
            why.append("I6_duplicate_event")
        if lam == "spawn" and (s_, t_) in ctx.spawn_pairs:
            why.append("I6_duplicate_spawn")
        st = ctx.spawn_ts.get(s_)
        if st is not None and ts < st:
            why.append("I7_actor_not_yet_created")
        if lam == "spawn":
            fa = ctx.first_act.get(t_)
            if fa is not None and fa < ts:
                why.append("I8_child_acts_before_creation")
            if hardened and ntype(g, t_) == "process" and (t_ in ROOTS or t_ in ctx.spawn_ts):
                why.append("H1_second_creation")
        sq = seq(edit.edge_id)
        if sq is not None and edit.edge_id not in ctx.ids:
            ext = ctx.extent(sq[0])
            if ctx.lossless and ext is not None and (sq[1] < ext[0] - 1 or sq[1] > ext[1] + 1):
                why.append("I9_stream_gap")
            if _mono_violation(ctx.per_src.get((s_, sq[0]), []), sq[1], ts):
                why.append("I10_actor_stream_order")
            if hardened and _mono_violation(ctx.stream.get(sq[0], []), sq[1], ts, tol=ctx.order_tolerance):
                why.append("H2_global_stream_order")
        return bool(why), why

    if isinstance(edit, Retime):
        e = ctx.edges[edit.edge_id]
        ts = edit.timestamp
        if ts == e.timestamp:
            return False, []
        if ts < 0:
            why.append("R1_clock")
        if ctx.unique_events and (e.source_id, e.target_id, etype(e), ts) in ctx.sigs:
            why.append("R2_duplicate_event")
        st = ctx.spawn_ts.get(e.source_id)
        if st is not None and ts < st:
            why.append("R3_actor_not_yet_created")
        if etype(e) == "spawn":
            fa = ctx.first_act.get(e.target_id)
            if fa is not None and fa < ts:
                why.append("R4_child_acts_before_creation")
        sq = seq(e.edge_id)
        if sq is not None:
            if _mono_violation(ctx.per_src.get((e.source_id, sq[0]), []), sq[1], ts, exclude=e.edge_id):
                why.append("R5_actor_stream_order")
            if hardened and _mono_violation(ctx.stream.get(sq[0], []), sq[1], ts, exclude=e.edge_id,
                                            tol=ctx.order_tolerance):
                why.append("H2_global_stream_order")
        return bool(why), why

    if isinstance(edit, Reattribute):
        e = ctx.edges[edit.edge_id]
        q = edit.source_id
        if q == e.source_id:
            return False, []
        lam = etype(e)
        if q not in g.nodes:
            why.append("F1_dangling")
        elif not typing_ok(g, lam, q, e.target_id):
            why.append("F2_typing")
        if q == e.target_id:
            why.append("F3_self_loop")
        if ctx.unique_events and (q, e.target_id, lam, e.timestamp) in ctx.sigs:
            why.append("F4_duplicate_event")
        if lam == "spawn" and (q, e.target_id) in ctx.spawn_pairs:
            why.append("F4_duplicate_spawn")
        st = ctx.spawn_ts.get(q)
        if st is not None and e.timestamp < st:
            why.append("F5_actor_not_yet_created")
        sq = seq(e.edge_id)
        if sq is not None and _mono_violation(ctx.per_src.get((q, sq[0]), []), sq[1], e.timestamp):
            why.append("F6_actor_stream_order")
        return bool(why), why

    raise TypeError(f"Theorem 2 covers Delete/Insert/Retime/Reattribute, got {edit!r}")


# ---------------------------------------------------------------------
# Evasion sets for the adaptive attacker
# ---------------------------------------------------------------------

def retime_window(ctx: Context, edge_id: str, hardened: bool = False) -> tuple[float, float]:
    """[L, U]: every timestamp in it (bar signature collisions) is undetected."""
    e = ctx.edges[edge_id]
    lo, hi = 0.0, float("inf")
    st = ctx.spawn_ts.get(e.source_id)
    if st is not None:
        lo = max(lo, st)
    if etype(e) == "spawn":
        fa = ctx.first_act.get(e.target_id)
        if fa is not None:
            hi = min(hi, fa)
    sq = seq(e.edge_id)
    if sq is not None:
        lists = [ctx.per_src.get((e.source_id, sq[0]), [])]
        if hardened:
            lists.append(ctx.stream.get(sq[0], []))
        for lst in lists:
            pred, succ = Context.neighbours(lst, sq[1], exclude=e.edge_id)
            if pred is not None:
                lo = max(lo, pred)
            if succ is not None:
                hi = min(hi, succ)
    return lo, hi


def alternative_actors(ctx: Context, edge_id: str, hardened: bool = False) -> list[str]:
    """A(e): processes the edge can be blamed on without any rule firing."""
    e = ctx.edges[edge_id]
    return [
        q for q in ctx.processes
        if q != e.source_id and not predict(ctx, Reattribute(edge_id, q), hardened)[0]
    ]
