#!/usr/bin/env python3
"""
Journal item 5: baselines vs the invariant engines.

Task S  synthetic, oblivious (K0) random poisoning -- EDGE level
        (insert / reorder / forge records; deletions have no edge to score)
Task G  synthetic, GRAPH level: clean vs {K0 mixed, deletion-only,
        K2 substitution, K2 blame shift, K2 retime, K2 process erasure}
Task T  real testbed, GRAPH level: untampered captures vs tools T1-T9
        (needs scripts/run_testbed.py first)

Protocol: train seeds and test seeds are disjoint; supervised models are
trained on tampered TRAINING graphs; unsupervised ones fit on clean training
graphs; thresholds (edge F1) are chosen on training graphs only.

Outputs: results/baselines/baselines.{json,md}
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import statistics as st
import sys
import time
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score, f1_score, roc_auc_score

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.detection.adaptive_attack import blame_shift, erase_event, erase_process, retime
from src.detection.poisoning_injection import inject_poisoning
from src.detection.rule_engine import default_rule_engine, edge_scores, graph_score, hardened_rule_engine
from src.eval.baselines import ALL
from src.formal.detectability import Context, alternative_actors
from src.formal.edits import apply_edits, canonicalize, deep_copy
from src.formal.model import ROOTS
from src.graph_construction.synthetic import generate_synthetic_graph

OUT = ROOT / "results" / "baselines"
CFG = dict(num_processes=40, num_files=60, num_network=10, target_edges=1500)


class RuleMethod:
    def __init__(self, name, factory):
        self.name, self.factory = name, factory

    def fit(self, *a, **k):
        return self

    def score(self, g):
        s = edge_scores(self.factory(), g)
        return {e.edge_id: s.get(e.edge_id, 0.0) for e in g.edges}

    def gscore(self, g):
        return graph_score(self.factory(), g)


def methods(seed):
    return [RuleMethod("Rule engine B", default_rule_engine),
            RuleMethod("Rule engine H", hardened_rule_engine)] + [M(seed=seed) for M in ALL]


def gscore(m, g):
    if hasattr(m, "gscore"):
        return m.gscore(g)
    s = m.score(g)
    return max(s.values()) if s else 0.0


def k0(g, seed, n=15, kinds=("del", "ins", "reo", "for")):
    r = inject_poisoning(deep_copy(g), num_deletions=n if "del" in kinds else 0,
                         num_insertions=n if "ins" in kinds else 0,
                         num_reorderings=n if "reo" in kinds else 0,
                         num_forgeries=n if "for" in kinds else 0, seed=seed)
    present = {e.edge_id for e in r.graph.edges}
    return r.graph, {ev.edge_id for ev in r.events if ev.edge_id in present}


def k2(g, kind, seed):
    rng = random.Random(seed)
    ctx = Context.of(g)
    picks = rng.sample([e for e in g.edges if e.edge_type.value != "spawn"], 5)
    edits = []
    if kind == "substitute":
        for e in picks:  # sequential plans on the evolving graph
            ctx = Context.of(g if not edits else apply_edits(g, edits))
            edits += erase_event(ctx, e.edge_id, "C2", rng).edits
    elif kind == "blame":
        for e in picks:
            alts = alternative_actors(ctx, e.edge_id, True)
            if alts:
                edits += blame_shift(ctx, e.edge_id, rng.choice(alts)).edits
    elif kind == "retime":
        for e in picks:
            edits += retime(ctx, e.edge_id, rng.uniform(-50, 50), True).edits
    elif kind == "erase_process":
        p = rng.choice([q for q in ctx.processes if q not in ROOTS])
        edits += erase_process(ctx, p, "renumber", rng).edits
    return canonicalize(apply_edits(g, edits))


def edge_metrics(m, graphs_labels, thr):
    ys, ss = [], []
    for g, lab in graphs_labels:
        s = m.score(g)
        for e in g.edges:
            ys.append(1 if e.edge_id in lab else 0)
            ss.append(s.get(e.edge_id, 0.0))
    ys, ss = np.array(ys), np.array(ss)
    return {"auroc": float(roc_auc_score(ys, ss)), "auprc": float(average_precision_score(ys, ss)),
            "f1": float(f1_score(ys, ss > thr))}


def best_threshold(m, graphs_labels):
    ys, ss = [], []
    for g, lab in graphs_labels:
        s = m.score(g)
        for e in g.edges:
            ys.append(1 if e.edge_id in lab else 0)
            ss.append(s.get(e.edge_id, 0.0))
    ys, ss = np.array(ys), np.array(ss)
    cands = np.unique(np.quantile(ss, np.linspace(0.5, 0.999, 120)))
    return float(max(cands, key=lambda t: f1_score(ys, ss > t)))


def graph_metrics(neg, pos):
    y = np.r_[np.zeros(len(neg)), np.ones(len(pos))]
    s = np.r_[neg, pos]
    au = float(roc_auc_score(y, s)) if len(set(s)) > 1 else 0.5
    return {"auroc": au, "tpr_at_fpr0": float(np.mean(np.array(pos) > max(neg)))}


def task_synthetic(a):
    train = [generate_synthetic_graph(**CFG, seed=100 + s) for s in range(a.train)]
    test = [generate_synthetic_graph(**CFG, seed=s) for s in range(a.test)]
    train_t = [k0(g, 1000 + i) for i, g in enumerate(train)]
    test_t = [k0(g, 2000 + i, kinds=("ins", "reo", "for")) for i, g in enumerate(test)]
    res_edge, res_graph = {}, {}
    classes = {
        "K0 mixed": [k0(g, 3000 + i)[0] for i, g in enumerate(test)],
        "K0 deletion only": [k0(g, 4000 + i, kinds=("del",))[0] for i, g in enumerate(test)],
        "K2 substitution": [k2(g, "substitute", 5000 + i) for i, g in enumerate(test)],
        "K2 blame shift": [k2(g, "blame", 6000 + i) for i, g in enumerate(test)],
        "K2 retime": [k2(g, "retime", 7000 + i) for i, g in enumerate(test)],
        "K2 process erasure": [k2(g, "erase_process", 8000 + i) for i, g in enumerate(test)],
    }
    for m in methods(a.seed):
        t0 = time.time()
        m.fit(train, [g for g, _ in train_t], [l for _, l in train_t])
        thr = 0.0 if isinstance(m, RuleMethod) else best_threshold(m, train_t)
        res_edge[m.name] = edge_metrics(m, test_t, thr)
        neg = [gscore(m, g) for g in test]
        res_graph[m.name] = {c: graph_metrics(neg, [gscore(m, g) for g in gs]) for c, gs in classes.items()}
        print(f"{m.name}: edge {res_edge[m.name]}  ({time.time() - t0:.0f}s)", flush=True)
    return res_edge, res_graph


def task_testbed(a):
    from src.testbed.jsonl import load_log
    base = ROOT / "data" / "raw" / "testbed"
    if not base.exists():
        return None
    clean = sorted(base.glob("*.jsonl"))
    tamp = sorted((base / "tampered").glob("*.jsonl"))
    if not clean or not tamp:
        return None
    idx = lambda p: int(p.stem.split("__")[0].split("_")[1])
    tr_clean = [load_log(p) for p in clean if idx(p) < a.tb_train]
    te_clean = [load_log(p) for p in clean if idx(p) >= a.tb_train]
    by_tool_tr, by_tool_te = [], {}
    for p in tamp:
        cap, tool = p.stem.split("__")
        g = load_log(p)
        if idx(p) < a.tb_train:
            g0 = load_log(base / f"{cap}.jsonl")
            sig0 = {(e.edge_id, e.source_id, e.target_id, e.edge_type, e.timestamp) for e in g0.edges}
            lab = {e.edge_id for e in g.edges
                   if (e.edge_id, e.source_id, e.target_id, e.edge_type, e.timestamp) not in sig0}
            by_tool_tr.append((tool, g, lab))
        else:
            by_tool_te.setdefault(tool, []).append(g)
    res, res_seen = {}, {}
    for m in methods(a.seed):
        t0 = time.time()
        supervised = m.name.endswith("(supervised)")
        res[m.name], res_seen[m.name] = {}, {}
        if not supervised:
            m.fit(tr_clean, None, None)
            neg = [gscore(m, g) for g in te_clean]
            for t, gs in sorted(by_tool_te.items()):
                res[m.name][t] = res_seen[m.name][t] = graph_metrics(neg, [gscore(m, g) for g in gs])
        else:
            # (a) leave-one-tool-out: the tested tool is never seen in training
            for t, gs in sorted(by_tool_te.items()):
                mm = type(m)(seed=a.seed)
                tr = [(g, l) for tool, g, l in by_tool_tr if tool != t]
                mm.fit(tr_clean, [g for g, _ in tr], [l for _, l in tr])
                neg = [gscore(mm, g) for g in te_clean]
                res[m.name][t] = graph_metrics(neg, [gscore(mm, g) for g in gs])
            # (b) all tools seen in training (optimistic, known-attack setting)
            m.fit(tr_clean, [g for _, g, _ in by_tool_tr], [l for _, _, l in by_tool_tr])
            neg = [gscore(m, g) for g in te_clean]
            for t, gs in sorted(by_tool_te.items()):
                res_seen[m.name][t] = graph_metrics(neg, [gscore(m, g) for g in gs])
        print(f"{m.name}: testbed done ({time.time() - t0:.0f}s)", flush=True)
    return {"loto": res, "seen": res_seen}


def write_md(out):
    L = ["# Baselines vs invariant engines (generated by scripts/run_baselines.py)", "",
         f"Synthetic: {out['config']['train']} training seeds, {out['config']['test']} disjoint test seeds, "
         f"{CFG['num_processes']} processes / {CFG['num_files']} files / {CFG['num_network']} endpoints / "
         f"~{CFG['target_edges']} records; K0 = 15 edits per type.", "",
         "## Task S — edge level, oblivious random poisoning (insert/reorder/forge)", "",
         "| Method | AUROC | AUPRC | F1 |", "|---|---|---|---|"]
    for m, r in out["edge"].items():
        L.append(f"| {m} | {r['auroc']:.3f} | {r['auprc']:.3f} | {r['f1']:.3f} |")
    tb = out.get("testbed") or {}
    for title, table in (("Task G — synthetic, graph level", out.get("graph")),
                         ("Task T — real testbed, graph level; supervised models leave-one-tool-out", tb.get("loto")),
                         ("Task T (optimistic) — supervised models trained on every tool", tb.get("seen"))):
        if not table:
            continue
        classes = list(next(iter(table.values())).keys())
        L += ["", f"## {title}: AUROC / detection rate at zero false alarms", "",
              "| Method | " + " | ".join(classes) + " |", "|---|" + "---|" * len(classes)]
        for m, r in table.items():
            L.append(f"| {m} | " + " | ".join(f"{r[c]['auroc']:.2f} / {r[c]['tpr_at_fpr0']:.2f}" for c in classes) + " |")
    L += ["", f"Runtime: {out['runtime_s']:.0f} s"]
    (OUT / "baselines.md").write_text("\n".join(L) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", type=int, default=20)
    ap.add_argument("--test", type=int, default=20)
    ap.add_argument("--tb-train", type=int, default=6)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--skip-synthetic", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    prev = json.loads((OUT / "baselines.json").read_text()) if (OUT / "baselines.json").exists() else {}
    if a.skip_synthetic and prev:
        edge, graph = prev["edge"], prev["graph"]
    else:
        edge, graph = task_synthetic(a)
    tb = task_testbed(a)
    out = {"config": vars(a), "edge": edge, "graph": graph, "testbed": tb, "runtime_s": time.time() - t0}
    (OUT / "baselines.json").write_text(json.dumps(out, indent=2))
    write_md(out)
    print((OUT / "baselines.md").read_text())


if __name__ == "__main__":
    main()
