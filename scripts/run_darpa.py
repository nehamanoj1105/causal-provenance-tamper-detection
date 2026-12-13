#!/usr/bin/env python3
"""
DARPA TC E3 (Theia) evaluation for the journal (framing (a)).

Stage 1  raw stream (ALL CDM event types): which capture axioms does the
         published capture actually satisfy?  (Corollary 1 on real data)
Stage 2  mapped projection cut into windows of W consecutive events; per
         window: clean verdicts, oblivious (K0) random poisoning, and the
         white-box (K2) adversary, against engines that only use axioms the
         capture satisfies (A8 is dropped: Theia sequence numbers are not
         gap-free), with and without a per-stream count anchor.

Streams are per process (pi = subject): Theia's `sequence` is strictly
increasing and time-ordered within a subject but not across subjects.

Outputs: results/darpa/darpa_results.{json,md}
Usage:   python3 scripts/run_darpa.py [--files ...] [--window 25000] [--windows 8]
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import statistics as st
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.detection.adaptive_attack import blame_shift, erase_event, erase_process, retime
from src.detection.poisoning_injection import inject_poisoning
from src.detection.rule_engine import (
    SequenceAnchorRule, SequenceGapRule, alert_keys, default_rule_engine, edge_scores, graph_flagged,
    hardened_rule_engine, new_alerts, sequence_anchors,
)
from src.formal.detectability import Context, alternative_actors, retime_window
from src.formal.edits import apply_edits, deep_copy
from src.formal.model import check_capture_model
from src.graph_construction.cdm_stream import MAPPED, load_stream
from src.graph_construction.schema import EdgeType, NodeType, ProvenanceEdge, ProvenanceGraph, ProvenanceNode

OUT = ROOT / "results" / "darpa"
NT = {"process": NodeType.PROCESS, "file": NodeType.FILE, "network": NodeType.NETWORK, "other": NodeType.FILE}


# ---------------------------------------------------------------- stage 1
def raw_stream_report(s) -> dict:
    ev = s.events
    by_subj = collections.defaultdict(list)
    for i, e in enumerate(ev):
        by_subj[e[3]].append((e[0], e[1], i))
    dup = gaps = present = inv_ts = order_breaks = 0
    for v in by_subj.values():
        seqs = [x[0] for x in v]
        dup += len(seqs) - len(set(seqs))
        order_breaks += sum(a > b for a, b in zip(seqs, seqs[1:]))        # file order vs seq
        sv = sorted(v)
        inv_ts += sum(a[1] > b[1] for a, b in zip(sv, sv[1:]))             # A10 per stream
        present += len(set(seqs))
        gaps += max(seqs) - min(seqs) + 1 - len(set(seqs))
    clones = [e for e in ev if e[2] in ("EVENT_CLONE", "EVENT_FORK")]
    created = collections.Counter(e[4] for e in clones)
    first_act = {}
    for e in ev:
        first_act.setdefault(e[3], e[1])
    clone_ts = {}
    for e in clones:
        clone_ts.setdefault(e[4], e[1])
    a9 = sum(1 for e in ev if e[3] in clone_ts and e[1] < clone_ts[e[3]])
    parent_agree = sum(1 for e in clones if s.parent.get(e[4], -2) == e[3])
    procs = [i for i, k in s.kind.items() if k == "process"]
    acting = set(by_subj)
    return {
        "events_all_types": len(ev), "entities": len(s.kind), "processes": len(procs),
        "streams": len(by_subj),
        "A10_per_stream_inversions": inv_ts,
        "file_order_vs_seq_breaks": order_breaks,
        "A1_duplicate_seq_in_stream": dup,
        "A8_index_coverage": present / (present + gaps) if present + gaps else 1.0,
        "A8_streams_gap_free": sum(1 for v in by_subj.values()
                                   if max(x[0] for x in v) - min(x[0] for x in v) + 1 == len({x[0] for x in v})),
        "A7_processes_created_in_capture": sum(1 for p in procs if created[p] >= 1),
        "A7_processes_created_twice": sum(1 for p in procs if created[p] > 1),
        "A7_acting_without_creation": sum(1 for p in acting if created[p] == 0),
        "A7_clone_parent_matches_parentSubject": parent_agree / len(clones) if clones else float("nan"),
        "A9_events_before_creation": a9,
        "A3_dangling_mapped": sum(1 for e in ev if e[2] in MAPPED and (e[3] not in s.kind or e[4] not in s.kind)),
    }


# ---------------------------------------------------------------- stage 2
def project(s, base_ns):
    """Mapped events as (ts, type, subj, obj, seq), time-ordered."""
    out = []
    for seq, ts, t, a, b, _h in s.events:
        lam = MAPPED.get(t)
        if lam is None or a < 0 or b < 0 or a not in s.kind or b not in s.kind:
            continue
        if lam in ("read", "write") and s.kind[b] == "network":
            lam = "connect"
        out.append(((ts - base_ns) / 1e9, lam, a, b, seq))
    out.sort(key=lambda x: (x[0], x[4]))
    return out


def window_graph(s, evs):
    g = ProvenanceGraph()
    for ts, lam, a, b, seq in evs:
        for n in (a, b):
            if n not in g.nodes:
                g.nodes[f"n{n}"] = None  # placeholder, filled below
    g.nodes = {}
    for ts, lam, a, b, seq in evs:
        for n in (a, b):
            k = f"n{n}"
            if k not in g.nodes:
                g.nodes[k] = ProvenanceNode(k, NT[s.kind[n]], s.label.get(n, ""))
        g.edges.append(ProvenanceEdge(f"s{a}_{seq}", f"n{a}", f"n{b}", EdgeType(lam), ts))
    spawned = {e.target_id for e in g.edges if e.edge_type.value == "spawn"}
    roots = frozenset(n for n, v in g.nodes.items() if v.node_type.value == "process" and n not in spawned)
    return g, roots


def engines(clean, roots):
    def strip(eng):
        eng.rules = [r for r in eng.rules if not isinstance(r, SequenceGapRule)]
        return eng
    b = strip(default_rule_engine(roots))
    h = strip(hardened_rule_engine(roots=roots))
    ha = strip(hardened_rule_engine(roots=roots))
    ha.rules.append(SequenceAnchorRule(sequence_anchors(clean, with_count=True)))
    return {"B'": b, "H'": h, "H'+count-anchor": ha}


def run_window(g, roots, rng, a):
    eng = engines(g, roots)
    r = {"events": len(g.edges), "nodes": len(g.nodes),
         "processes": sum(v.node_type.value == "process" for v in g.nodes.values()), "roots": len(roots)}
    rep = check_capture_model(g, roots=roots, lossless=False)
    r["clean_axiom_failures"] = rep.failures
    r["clean_flagged"] = {k: graph_flagged(e, g) for k, e in eng.items()}
    base_rules = {rr.rule: len(rr.violations) for rr in eng["H'"].run(g) if not rr.passed}
    r["clean_rule_hits"] = base_rules
    # differential decisions: only alerts beyond the clean baseline count
    # (identical to graph_flagged on windows with no capture faults)
    base = {k: alert_keys(e, g) for k, e in eng.items()}
    flag = lambda k, gg: new_alerts(eng[k], base[k], gg)

    # K0 random poisoning, one type at a time
    k0 = {}
    for kind in ("deletion", "insertion", "reordering", "dependency_forgery"):
        n = {k: 0 for k in ("num_deletions", "num_insertions", "num_reorderings", "num_forgeries")}
        key = {"deletion": "num_deletions", "insertion": "num_insertions",
               "reordering": "num_reorderings", "dependency_forgery": "num_forgeries"}[kind]
        n[key] = a.k0
        res = inject_poisoning(deep_copy(g), seed=rng.randint(0, 10**9), **n)
        g2 = res.graph
        lab = {ev.edge_id for ev in res.events}
        present = {e.edge_id for e in g2.edges}
        row = {"flagged": {k: flag(k, g2) for k in eng}}
        if kind != "deletion":
            for k, e in eng.items():
                clean_hits = set(edge_scores(e, g))
                hits = set(edge_scores(e, g2)) - clean_hits  # alerts not already present on clean data
                tp = len(hits & lab & present)
                fp = len(hits - lab)
                fn = len((lab & present) - hits)
                p = tp / (tp + fp) if tp + fp else 0.0
                rc = tp / (tp + fn) if tp + fn else 0.0
                row[k] = {"precision": p, "recall": rc, "f1": 2 * p * rc / (p + rc) if p + rc else 0.0}
        k0[kind] = row
    r["K0"] = k0

    # K2 adaptive (the attacker knows A8 is not checked on this capture)
    ctx = Context.of(g)
    ctx.lossless = False
    sample = rng.sample(g.edges, min(a.sample, len(g.edges)))
    ev = lambda gg: {k: not flag(k, gg) for k in eng}
    g1 = {}
    for cap in ("C1", "C2", "C3"):
        rows = []
        for e in sample:
            plan = erase_event(ctx, e.edge_id, cap, rng)
            rows.append(ev(apply_edits(g, plan.edits)) if plan.feasible else {k: False for k in eng})
        g1[cap] = {k: sum(x[k] for x in rows) / len(rows) for k in eng}
    r["K2_G1_erase"] = g1
    procs = [p for p in ctx.processes if p not in roots]
    rows = []
    for p in rng.sample(procs, min(a.procs, len(procs))):
        plan = erase_process(ctx, p, "substitute", rng)
        if plan.feasible:
            rows.append(ev(apply_edits(g, plan.edits)))
    r["K2_G2_erase_process_substitute"] = {k: sum(x[k] for x in rows) / len(rows) for k in eng} if rows else None
    alts, shifted = [], []
    for e in sample:
        A = alternative_actors(ctx, e.edge_id, True)
        alts.append(len(A))
        if A:
            shifted.append(ev(apply_edits(g, blame_shift(ctx, e.edge_id, rng.choice(A)).edits)))
    r["K2_G3_blame"] = {"alt_actors_median": st.median(alts), "has_alt": sum(x > 0 for x in alts) / len(alts),
                        "evasion": {k: sum(x[k] for x in shifted) / len(shifted) for k in eng} if shifted else None}
    back = {"B'": [], "H'": []}
    for e in sample:
        for hd, k in ((False, "B'"), (True, "H'")):
            lo, _ = retime_window(ctx, e.edge_id, hd)
            back[k].append(e.timestamp - lo)
    r["K2_G4_backdate_median_s"] = {k: st.median(v) for k, v in back.items()}
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", nargs="+", default=[
        "data/raw/e3/ta1-theia-e3-official-5m.json.tar.gz",
        "data/raw/e3/ta1-theia-e3-official-3.json.tar.gz"])
    ap.add_argument("--window", type=int, default=25000)
    ap.add_argument("--windows", type=int, default=8)
    ap.add_argument("--k0", type=int, default=25)
    ap.add_argument("--sample", type=int, default=40)
    ap.add_argument("--procs", type=int, default=10)
    a = ap.parse_args()
    t0 = time.time()
    out = {"config": vars(a), "datasets": {}}
    for f in a.files:
        name = Path(f).name.split(".json")[0]
        ts = time.time()
        s = load_stream(ROOT / f)
        raw = raw_stream_report(s)
        print(name, "loaded", len(s.events), f"{time.time() - ts:.0f}s", flush=True)
        base = min(e[1] for e in s.events if e[1] > 0)
        evs = project(s, base)
        n_win = len(evs) // a.window
        picks = sorted(set(round(i * (n_win - 1) / max(1, a.windows - 1)) for i in range(a.windows))) if n_win else []
        wins = []
        for w in picks:
            g, roots = window_graph(s, evs[w * a.window:(w + 1) * a.window])
            rng = random.Random(1000 * w + len(name))
            tw = time.time()
            wr = run_window(g, roots, rng, a)
            wr["window"] = w
            wins.append(wr)
            print(f"  window {w}: {time.time() - tw:.0f}s clean={wr['clean_flagged']}", flush=True)
        out["datasets"][name] = {"raw": raw, "mapped_events": len(evs), "windows": wins}
        del s
    out["runtime_s"] = time.time() - t0
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "darpa_results.json").write_text(json.dumps(out, indent=2, default=str))
    write_md(out)
    print((OUT / "darpa_results.md").read_text())


def write_md(out):
    m = lambda xs: (f"{100 * st.mean(xs):.1f} ± {100 * st.pstdev(xs):.1f}" if xs else "–")
    L = ["# DARPA TC E3 Theia (generated by scripts/run_darpa.py)", ""]
    for name, d in out["datasets"].items():
        r = d["raw"]
        W = d["windows"]
        engs = list(W[0]["clean_flagged"]) if W else []
        L += [f"## {name}", "",
              f"Raw stream: {r['events_all_types']:,} events (all CDM types), {r['entities']:,} entities, "
              f"{r['processes']:,} processes, {r['streams']:,} per-process streams; "
              f"mapped projection: {d['mapped_events']:,} events; {len(W)} windows of "
              f"{out['config']['window']:,} events.", "",
              "### Which capture axioms hold on the raw stream (Corollary 1)", "",
              "| Property | Value |", "|---|---|",
              f"| A10 time order within a stream: inversions | {r['A10_per_stream_inversions']} |",
              f"| A1 duplicate sequence numbers within a stream | {r['A1_duplicate_seq_in_stream']} |",
              f"| A8 index coverage (present / span) | {100 * r['A8_index_coverage']:.1f} % |",
              f"| A8 gap-free streams | {r['A8_streams_gap_free']:,} / {r['streams']:,} |",
              f"| A7 processes created inside the capture | {r['A7_processes_created_in_capture']:,} |",
              f"| A7 processes created twice | {r['A7_processes_created_twice']} |",
              f"| A7 acting processes with no creation record (alive at start) | {r['A7_acting_without_creation']:,} |",
              f"| CLONE parent agrees with Subject.parentSubject | {100 * r['A7_clone_parent_matches_parentSubject']:.1f} % |",
              f"| A9 events before their actor's creation | {r['A9_events_before_creation']} |",
              f"| A3 dangling references (mapped types) | {r['A3_dangling_mapped']} |", "",
              "### Clean windows", "",
              "| Engine | Windows flagged |", "|---|---|"]
        for k in engs:
            L.append(f"| {k} | {sum(w['clean_flagged'][k] for w in W)} / {len(W)} |")
        hits = collections.Counter()
        for w in W:
            hits.update(w["clean_rule_hits"])
        L += ["", f"Rule hits on clean windows (H'): {dict(hits) or 'none'}", "",
              "### Oblivious random poisoning (K0, per type) — graph-level detection (%) and edge-level F1", "",
              "| Attack | " + " | ".join(f"{k} det." for k in engs) + " | " + " | ".join(f"{k} F1" for k in engs) + " |",
              "|---|" + "---|" * (2 * len(engs))]
        for kind in ("deletion", "insertion", "reordering", "dependency_forgery"):
            det = [m([w["K0"][kind]["flagged"][k] for w in W]) for k in engs]
            f1 = [m([w["K0"][kind][k]["f1"] for w in W]) if kind != "deletion" else "–" for k in engs]
            L.append(f"| {kind} | " + " | ".join(det) + " | " + " | ".join(f1) + " |")
        L += ["", "### White-box adversary (K2) — evasion rate (%)", "",
              "| Goal | " + " | ".join(engs) + " |", "|---|" + "---|" * len(engs)]
        for cap, lab in (("C1", "G1 erase, delete only"), ("C2", "G1 erase, substitute"), ("C3", "G1 erase, delete/re-parent")):
            L.append(f"| {lab} | " + " | ".join(m([w['K2_G1_erase'][cap][k] for w in W]) for k in engs) + " |")
        g2 = [w["K2_G2_erase_process_substitute"] for w in W if w["K2_G2_erase_process_substitute"]]
        L.append("| G2 erase process, substitute | " + " | ".join(m([x[k] for x in g2]) for k in engs) + " |")
        g3 = [w["K2_G3_blame"]["evasion"] for w in W if w["K2_G3_blame"]["evasion"]]
        L.append("| G3 blame shift | " + " | ".join(m([x[k] for x in g3]) for k in engs) + " |")
        L += ["", f"- Events with ≥1 undetectable alternative actor: {m([w['K2_G3_blame']['has_alt'] for w in W])} %; "
              f"median |A(e)| per window: {st.median(w['K2_G3_blame']['alt_actors_median'] for w in W):.0f} "
              f"(of median {st.median(w['processes'] for w in W):.0f} processes)",
              f"- Median undetectable backdating window: B' {1e6 * st.median(w['K2_G4_backdate_median_s']['B' + chr(39)] for w in W):.1f} µs, "
              f"H' {1e6 * st.median(w['K2_G4_backdate_median_s']['H' + chr(39)] for w in W):.1f} µs", ""]
    L.append(f"Runtime: {out['runtime_s']:.0f} s")
    (OUT / "darpa_results.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
