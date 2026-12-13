#!/usr/bin/env python3
"""
Journal extension: theory validation + adaptive-adversary evaluation.

For each seed it
  1. checks Theorem 1 (clean G in M and accepted by both engines),
  2. checks Theorem 2 (closed-form detectability == engine) on random edits,
  3. checks Theorem 4 (hardened accepted set == M) on random multi-edit graphs,
  4. runs naive (K0) vs adaptive (K2) adversaries for goals G1-G4 against the
     base, hardened and hardened+anchor engines, verifying every plan with
     the real engine (and M-membership for Theorem 3).

Outputs (no hand-typed numbers downstream):
  results/adaptive/adaptive_results.json   per-seed + aggregate
  results/adaptive/adaptive_results.md     human-readable tables
  docs/journal_extension/tex/generated/*.tex  LaTeX tables / macros

Usage:  python3 scripts/run_adaptive.py [--seeds 10] [--quick]
"""

from __future__ import annotations

import argparse
import json
import platform
import random
import statistics as st
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.detection.adaptive_attack import blame_shift, erase_event, erase_process, retime
from src.detection.rule_engine import (
    default_rule_engine, graph_flagged, hardened_rule_engine, sequence_anchors,
)
from src.formal.detectability import Context, alternative_actors, predict, retime_window
from src.formal.edits import Reattribute, Retime, apply_edits
from src.formal.model import ROOTS, check_capture_model, etype, in_capture_model
from src.formal.sampling import random_edit
from src.graph_construction.synthetic import generate_synthetic_graph

SEEDS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]
OUT = ROOT / "results" / "adaptive"
TEX = ROOT / "docs" / "journal_extension" / "tex" / "generated"


def rate(xs):
    return sum(xs) / len(xs) if xs else float("nan")


def run_seed(seed: int, a) -> dict:
    rng = random.Random(seed)
    g = generate_synthetic_graph(a.processes, a.files, a.network, target_edges=a.edges, seed=seed)
    engines = {
        "base": default_rule_engine(),
        "hardened": hardened_rule_engine(),
        "anchored": hardened_rule_engine(sequence_anchors(g)),
    }
    ctx = Context.of(g)
    r: dict = {"seed": seed, "edges": len(g.edges), "nodes": len(g.nodes)}

    # ---- Theorem 1 --------------------------------------------------
    r["thm1_clean_in_M"] = in_capture_model(g)
    r["thm1_clean_flagged"] = {k: graph_flagged(e, g) for k, e in engines.items()}

    # ---- Theorem 2 --------------------------------------------------
    mism = {"base": 0, "hardened": 0}
    detected = {"base": 0, "hardened": 0}
    for _ in range(a.thm2):
        ed = random_edit(ctx, rng)
        g2 = apply_edits(g, [ed])
        for name, hd in (("base", False), ("hardened", True)):
            p = predict(ctx, ed, hd)[0]
            real = graph_flagged(engines[name], g2)
            mism[name] += p != real
            detected[name] += real
    r["thm2"] = {"n": a.thm2, "mismatches": mism, "detected": detected}

    # ---- Theorem 4 --------------------------------------------------
    m4 = 0
    for _ in range(a.thm4):
        g2 = g
        for _ in range(rng.randint(2, 6)):
            g2 = apply_edits(g2, [random_edit(Context.of(g2), rng)])
        m4 += graph_flagged(engines["hardened"], g2) == in_capture_model(g2)
    r["thm4"] = {"n": a.thm4, "mismatches": m4}

    def evade(g2) -> dict:
        return {k: not graph_flagged(e, g2) for k, e in engines.items()}

    # ---- G1 erase(e) ------------------------------------------------
    sample = rng.sample(g.edges, min(a.sample, len(g.edges)))
    g1 = {}
    for cap in ("C1", "C2", "C3"):
        rows = []
        for e in sample:
            plan = erase_event(ctx, e.edge_id, cap, rng)
            g2 = apply_edits(g, plan.edits)
            ev = evade(g2) if plan.feasible else {k: False for k in engines}
            rows.append({"feasible": plan.feasible, "aux": plan.aux_cost,
                         "fab": plan.fabricated, "in_M": in_capture_model(g2), **ev})
        g1[cap] = {
            "evasion": {k: rate([x[k] for x in rows]) for k in engines},
            "in_M": rate([x["in_M"] for x in rows]),
            "aux_mean": st.mean(x["aux"] for x in rows),
            "aux_median": st.median(x["aux"] for x in rows),
            "fabricated_mean": st.mean(x["fab"] for x in rows),
            "feasible": rate([x["feasible"] for x in rows]),
        }
    r["G1"] = g1

    # ---- G2 erase_process(p) -----------------------------------------
    procs = [p for p in ctx.processes if p not in ROOTS]
    g2res = {}
    for strat in ("renumber", "substitute"):
        rows = []
        for p in procs:
            plan = erase_process(ctx, p, strat, rng)
            if not plan.feasible:
                rows.append({"feasible": False, "aux": plan.aux_cost, "fab": plan.fabricated,
                             "in_M": False, **{k: False for k in engines}})
                continue
            gg = apply_edits(g, plan.edits)
            rows.append({"feasible": True, "aux": plan.aux_cost, "fab": plan.fabricated,
                         "in_M": in_capture_model(gg), **evade(gg)})
        g2res[strat] = {
            "n": len(rows),
            "evasion": {k: rate([x[k] for x in rows]) for k in engines},
            "in_M": rate([x["in_M"] for x in rows]),
            "aux_mean": st.mean(x["aux"] for x in rows),
            "fabricated_mean": st.mean(x["fab"] for x in rows),
            "feasible": rate([x["feasible"] for x in rows]),
        }
    r["G2"] = g2res

    # ---- G3 blame_shift(e, q) ----------------------------------------
    naive, adaptive, nalts, has_alt = [], [], {"base": [], "hardened": []}, []
    for e in sample:
        q = rng.choice([p for p in ctx.processes if p != e.source_id])
        naive.append(not graph_flagged(engines["base"], apply_edits(g, [Reattribute(e.edge_id, q)])))
        for hd, name in ((False, "base"), (True, "hardened")):
            nalts[name].append(len(alternative_actors(ctx, e.edge_id, hd)))
        alts = alternative_actors(ctx, e.edge_id, True)
        has_alt.append(bool(alts))
        if alts:
            gg = apply_edits(g, blame_shift(ctx, e.edge_id, rng.choice(alts)).edits)
            adaptive.append({"in_M": in_capture_model(gg), **evade(gg)})
    r["G3"] = {
        "naive_evasion_base": rate(naive),
        "edges_with_alternative_actor": rate(has_alt),
        "alt_actors_mean": {k: st.mean(v) for k, v in nalts.items()},
        "alt_actors_median": {k: st.median(v) for k, v in nalts.items()},
        "candidate_actors": len(ctx.processes) - 1,
        "adaptive_evasion": {k: rate([x[k] for x in adaptive]) for k in engines},
        "adaptive_in_M": rate([x["in_M"] for x in adaptive]),
    }

    # ---- G4 retime(e, delta) -----------------------------------------
    back = {"base": [], "hardened": []}
    fwd = {"base": [], "hardened": []}
    for e in g.edges:
        for hd, name in ((False, "base"), (True, "hardened")):
            lo, hi = retime_window(ctx, e.edge_id, hd)
            back[name].append(e.timestamp - lo)
            fwd[name].append(min(hi - e.timestamp, 1e9))
    naive4 = {"base": [], "hardened": []}
    adapt4 = {"base": [], "hardened": []}
    achieved = {"base": [], "hardened": []}
    for e in sample:
        delta = rng.uniform(-50.0, 50.0)
        gn = apply_edits(g, [Retime(e.edge_id, max(0.0, e.timestamp + delta))])
        for hd, name in ((False, "base"), (True, "hardened")):
            naive4[name].append(not graph_flagged(engines[name], gn))
            plan = retime(ctx, e.edge_id, delta, hd)
            ga = apply_edits(g, plan.edits)
            adapt4[name].append(not graph_flagged(engines[name], ga))
            achieved[name].append(abs(plan.edits[0].timestamp - e.timestamp))
    def frac_ge(xs, t):
        return rate([x >= t for x in xs])
    r["G4"] = {
        "backdate_median": {k: st.median(v) for k, v in back.items()},
        "backdate_ge_1s": {k: frac_ge(v, 1.0) for k, v in back.items()},
        "backdate_ge_10s": {k: frac_ge(v, 10.0) for k, v in back.items()},
        "forward_median": {k: st.median(v) for k, v in fwd.items()},
        "naive_pm50_evasion": {k: rate(v) for k, v in naive4.items()},
        "adaptive_evasion": {k: rate(v) for k, v in adapt4.items()},
        "adaptive_achieved_shift_median": {k: st.median(v) for k, v in achieved.items()},
    }
    return r


def agg(values):
    vals = [v for v in values if v == v]
    if not vals:
        return {"mean": float("nan"), "std": float("nan")}
    return {"mean": st.mean(vals), "std": st.stdev(vals) if len(vals) > 1 else 0.0}


def flatten(d, pfx=""):
    out = {}
    for k, v in d.items():
        key = f"{pfx}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out[key] = v
        elif isinstance(v, bool):
            out[key] = float(v)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--processes", type=int, default=40)
    ap.add_argument("--files", type=int, default=60)
    ap.add_argument("--network", type=int, default=10)
    ap.add_argument("--edges", type=int, default=1500)
    ap.add_argument("--sample", type=int, default=150)
    ap.add_argument("--thm2", type=int, default=2000)
    ap.add_argument("--thm4", type=int, default=300)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    if a.quick:
        a.edges, a.sample, a.thm2, a.thm4, a.seeds = 400, 40, 300, 50, 2

    t0 = time.time()
    per_seed = []
    for s in SEEDS[: a.seeds]:
        ts = time.time()
        per_seed.append(run_seed(s, a))
        print(f"seed {s} done in {time.time() - ts:.1f}s", flush=True)

    flat = [flatten(r) for r in per_seed]
    keys = sorted(set().union(*flat))
    aggregate = {k: agg([f.get(k, float("nan")) for f in flat]) for k in keys}
    totals = {
        "thm2_edits": sum(r["thm2"]["n"] for r in per_seed),
        "thm2_mismatches_base": sum(r["thm2"]["mismatches"]["base"] for r in per_seed),
        "thm2_mismatches_hardened": sum(r["thm2"]["mismatches"]["hardened"] for r in per_seed),
        "thm4_graphs": sum(r["thm4"]["n"] for r in per_seed),
        "thm4_mismatches": sum(r["thm4"]["mismatches"] for r in per_seed),
        "thm1_clean_flagged_any": any(any(r["thm1_clean_flagged"].values()) for r in per_seed),
        "thm1_clean_all_in_M": all(r["thm1_clean_in_M"] for r in per_seed),
    }
    out = {
        "config": vars(a) | {"seeds_used": SEEDS[: a.seeds]},
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "runtime_s": time.time() - t0,
        "totals": totals,
        "aggregate": aggregate,
        "per_seed": per_seed,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "adaptive_results.json").write_text(json.dumps(out, indent=2))
    write_md(out)
    write_tex(out)
    print(json.dumps(totals, indent=2))
    print(f"total {out['runtime_s']:.1f}s")


# ---------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------

def _m(out, key, pct=True, dp=1):
    a = out["aggregate"][key]
    if pct:
        return f"{100 * a['mean']:.{dp}f} ± {100 * a['std']:.{dp}f}"
    return f"{a['mean']:.{dp}f} ± {a['std']:.{dp}f}"


ENG = ("base", "hardened", "anchored")


def write_md(out):
    t = out["totals"]
    L = ["# Adaptive-adversary evaluation (generated by scripts/run_adaptive.py)", ""]
    L.append(f"Seeds: {out['config']['seeds_used']}; graph: {out['config']['processes']} processes, "
             f"{out['config']['files']} files, {out['config']['network']} endpoints, "
             f"~{out['config']['edges']} edges. Values are mean ± std over seeds (%).")
    L += ["", "## Theory validation", "",
          f"- Theorem 1: every clean graph in M: **{t['thm1_clean_all_in_M']}**; "
          f"any clean graph flagged by any engine: **{t['thm1_clean_flagged_any']}**",
          f"- Theorem 2: {t['thm2_edits']} random single edits; prediction/engine mismatches: "
          f"base **{t['thm2_mismatches_base']}**, hardened **{t['thm2_mismatches_hardened']}**",
          f"- Theorem 4: {t['thm4_graphs']} random multi-edit graphs; (hardened accepts) != (G in M): "
          f"**{t['thm4_mismatches']}**", ""]
    L += ["## G1 erase one event — evasion rate (%)", "",
          "| Capability | Strategy | Base | Hardened | +Anchor | Result in M | Aux edits (mean) | Forged (mean) |",
          "|---|---|---|---|---|---|---|---|"]
    strat = {"C1": "delete only (K0/K1)", "C2": "substitute", "C3": "delete+renumber / reparent"}
    for c in ("C1", "C2", "C3"):
        L.append(f"| {c} | {strat[c]} | " + " | ".join(_m(out, f"G1.{c}.evasion.{k}") for k in ENG)
                 + f" | {_m(out, f'G1.{c}.in_M')} | {_m(out, f'G1.{c}.aux_mean', False)} | "
                 f"{_m(out, f'G1.{c}.fabricated_mean', False, 2)} |")
    L += ["", "## G2 erase a whole process (C4) — evasion rate (%)", "",
          "| Strategy | Base | Hardened | +Anchor | Result in M | Aux edits (mean) | Forged (mean) |",
          "|---|---|---|---|---|---|---|"]
    for s in ("renumber", "substitute"):
        L.append(f"| {s} | " + " | ".join(_m(out, f"G2.{s}.evasion.{k}") for k in ENG)
                 + f" | {_m(out, f'G2.{s}.in_M')} | {_m(out, f'G2.{s}.aux_mean', False)} | "
                 f"{_m(out, f'G2.{s}.fabricated_mean', False)} |")
    L += ["", "## G3 blame shift (C3)", "",
          f"- Naive (random actor) evasion vs base engine: {_m(out, 'G3.naive_evasion_base')} %",
          f"- Edges with ≥1 undetectable alternative actor (hardened): {_m(out, 'G3.edges_with_alternative_actor')} %",
          f"- Alternative actors per edge (mean): base {_m(out, 'G3.alt_actors_mean.base', False)}, "
          f"hardened {_m(out, 'G3.alt_actors_mean.hardened', False)} "
          f"(of {_m(out, 'G3.candidate_actors', False, 0)} candidates)",
          "- Adaptive evasion: " + ", ".join(f"{k} {_m(out, f'G3.adaptive_evasion.{k}')} %" for k in ENG),
          f"- Adaptive results in M (undetectable by ANY sound detector, Thm 3): {_m(out, 'G3.adaptive_in_M')} %",
          "", "## G4 retiming (C3)", "",
          "| Engine | Median backdate window (s) | Edges backdatable ≥1 s (%) | ≥10 s (%) | Naive ±50 s evasion (%) | Adaptive evasion (%) | Adaptive achieved shift, median (s) |",
          "|---|---|---|---|---|---|---|"]
    for k in ("base", "hardened"):
        L.append(f"| {k} | {_m(out, f'G4.backdate_median.{k}', False, 2)} | {_m(out, f'G4.backdate_ge_1s.{k}')} | "
                 f"{_m(out, f'G4.backdate_ge_10s.{k}')} | {_m(out, f'G4.naive_pm50_evasion.{k}')} | "
                 f"{_m(out, f'G4.adaptive_evasion.{k}')} | {_m(out, f'G4.adaptive_achieved_shift_median.{k}', False, 2)} |")
    L += ["", f"Runtime: {out['runtime_s']:.0f} s"]
    (OUT / "adaptive_results.md").write_text("\n".join(L) + "\n")


def write_tex(out):
    """LaTeX macros (one per number) + the two main tables."""
    TEX.mkdir(parents=True, exist_ok=True)
    def pm(key, pct=True, dp=1):
        a = out["aggregate"][key]
        s = 100 if pct else 1
        return f"${a['mean'] * s:.{dp}f}\\pm{a['std'] * s:.{dp}f}$"
    t = out["totals"]
    macros = [
        f"\\newcommand{{\\ThmTwoEdits}}{{{t['thm2_edits']:,}}}".replace(",", "{,}"),
        f"\\newcommand{{\\ThmTwoMisBase}}{{{t['thm2_mismatches_base']}}}",
        f"\\newcommand{{\\ThmTwoMisHard}}{{{t['thm2_mismatches_hardened']}}}",
        f"\\newcommand{{\\ThmFourGraphs}}{{{t['thm4_graphs']:,}}}".replace(",", "{,}"),
        f"\\newcommand{{\\ThmFourMis}}{{{t['thm4_mismatches']}}}",
        f"\\newcommand{{\\NumSeeds}}{{{len(out['config']['seeds_used'])}}}",
        f"\\newcommand{{\\GThreeHasAlt}}{{{pm('G3.edges_with_alternative_actor')}}}",
        f"\\newcommand{{\\GThreeAltMean}}{{{pm('G3.alt_actors_mean.hardened', False)}}}",
        f"\\newcommand{{\\GThreeNaive}}{{{pm('G3.naive_evasion_base')}}}",
        f"\\newcommand{{\\GThreeInM}}{{{pm('G3.adaptive_in_M')}}}",
        f"\\newcommand{{\\GOneCOneBase}}{{{pm('G1.C1.evasion.base')}}}",
        f"\\newcommand{{\\GOneCTwoAnch}}{{{pm('G1.C2.evasion.anchored')}}}",
        f"\\newcommand{{\\GOneCThreeHard}}{{{pm('G1.C3.evasion.hardened')}}}",
        f"\\newcommand{{\\GOneCThreeAnch}}{{{pm('G1.C3.evasion.anchored')}}}",
        f"\\newcommand{{\\GOneCThreeAux}}{{{pm('G1.C3.aux_mean', False)}}}",
        f"\\newcommand{{\\GTwoRenAux}}{{{pm('G2.renumber.aux_mean', False)}}}",
        f"\\newcommand{{\\GTwoRenHard}}{{{pm('G2.renumber.evasion.hardened')}}}",
        f"\\newcommand{{\\GTwoRenAnch}}{{{pm('G2.renumber.evasion.anchored')}}}",
        f"\\newcommand{{\\GTwoSubAnch}}{{{pm('G2.substitute.evasion.anchored')}}}",
        f"\\newcommand{{\\GTwoSubFab}}{{{pm('G2.substitute.fabricated_mean', False)}}}",
        f"\\newcommand{{\\GFourNaiveBase}}{{{pm('G4.naive_pm50_evasion.base')}}}",
        f"\\newcommand{{\\GFourNaiveHard}}{{{pm('G4.naive_pm50_evasion.hardened')}}}",
        f"\\newcommand{{\\GFourBackBase}}{{{pm('G4.backdate_median.base', False, 2)}}}",
        f"\\newcommand{{\\GFourBackHard}}{{{pm('G4.backdate_median.hardened', False, 2)}}}",
    ]
    (TEX / "adaptive_macros.tex").write_text("% generated by scripts/run_adaptive.py -- do not edit\n"
                                             + "\n".join(macros) + "\n")
    rows = []
    strat = {"C1": "delete only", "C2": "substitute", "C3": "delete+renumber"}
    for c in ("C1", "C2", "C3"):
        rows.append(f"G1 erase event & {c} & {strat[c]} & " + " & ".join(pm(f"G1.{c}.evasion.{k}") for k in ENG)
                    + f" & {pm(f'G1.{c}.in_M')} & {pm(f'G1.{c}.aux_mean', False)} \\\\")
    for s in ("renumber", "substitute"):
        rows.append(f"G2 erase process & C4 & {s} & " + " & ".join(pm(f"G2.{s}.evasion.{k}") for k in ENG)
                    + f" & {pm(f'G2.{s}.in_M')} & {pm(f'G2.{s}.aux_mean', False)} \\\\")
    rows.append("G3 blame shift & C3 & $q\\in A(e)$ & " + " & ".join(pm(f"G3.adaptive_evasion.{k}") for k in ENG)
                + f" & {pm('G3.adaptive_in_M')} & $0$ \\\\")
    rows.append("G4 retime & C3 & clamp to window & " + pm("G4.adaptive_evasion.base") + " & "
                + pm("G4.adaptive_evasion.hardened") + " & -- & -- & $0$ \\\\")
    table = (
        "% generated by scripts/run_adaptive.py -- do not edit\n"
        "\\begin{table*}[t]\\centering\\small\\setlength{\\tabcolsep}{3.5pt}\n"
        "\\caption{Adaptive (white-box) adversary: evasion rate (\\%, mean$\\pm$std over \\NumSeeds{} seeds) "
        "against the base engine, the hardened engine ($W_H=\\mathcal{M}$) and the hardened engine with "
        "sequence-extent anchors; share of tampered graphs that lie in $\\mathcal{M}$ (undetectable by any "
        "sound detector, Thm.~\\ref{thm:indist}); and auxiliary repair edits.}\n"
        "\\label{tab:adaptive}\n"
        "\\begin{tabular}{lllccccc}\\toprule\n"
        "Goal & Cap. & Strategy & Base & Hardened & +Anchor & In $\\mathcal{M}$ & Aux.\\ edits\\\\\\midrule\n"
        + "\n".join(rows) + "\n\\bottomrule\\end{tabular}\\end{table*}\n"
    )
    (TEX / "table_adaptive.tex").write_text(table)


if __name__ == "__main__":
    main()
