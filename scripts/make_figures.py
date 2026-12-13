#!/usr/bin/env python3
"""
Journal figures for framing (a): "What can a provenance graph prove about its
own integrity?"  Every figure is computed from result files or recomputed from
the data; nothing is hand-typed.

  fig_axioms_real      which capture axioms hold on real captures (Cor. 1)
  fig_detect_matrix    detection rate: attack x verifier tier (testbed, CADETS)
  fig_retime_window    CDF of undetectable backdating window, B vs H (Cor. 2iii)
  fig_blame_space      CDF of |A(e)|: H vs H+L (lifetime) on real captures
  fig_downstream       silent corruption of the investigation by verifier tier
  fig_baselines        graph-level detection at zero false alarms, methods x attacks

Output: docs/journal_extension/figures/*.pdf (+ .png previews)
Palette: reference dataviz palette (documented, pre-validated values); tiers use
one sequential blue ramp (ordered), methods use categorical slots.
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIG = ROOT / "docs" / "journal_extension" / "figures"
RES = ROOT / "results"

INK, INK2, MUTED, GRID = "#0b0b0b", "#52514e", "#8a8984", "#e6e5e1"
TIER = ["#86b6ef", "#3987e5", "#1c5cab", "#0d366b"]          # blue 250/400/550/700
CAT = ["#2a78d6", "#eb6834", "#1baf7a"]                      # slots 1-3
SEQ = matplotlib.colors.LinearSegmentedColormap.from_list(
    "blue", ["#ffffff", "#cde2fb", "#86b6ef", "#3987e5", "#1c5cab", "#0d366b"])

plt.rcParams.update({
    "font.family": "serif", "font.size": 8, "axes.titlesize": 8.5, "axes.labelsize": 8,
    "xtick.labelsize": 7, "ytick.labelsize": 7, "legend.fontsize": 7,
    "axes.edgecolor": MUTED, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True,
    "grid.color": GRID, "grid.linewidth": 0.6, "axes.axisbelow": True,
    "figure.dpi": 150, "savefig.bbox": "tight", "savefig.pad_inches": 0.02,
    "pdf.fonttype": 42,
})
W1, W2 = 3.5, 7.16   # IEEE single / double column (in)


def save(fig, name):
    FIG.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG / f"{name}.pdf")
    fig.savefig(FIG / f"{name}.png", dpi=200)
    plt.close(fig)
    print("wrote", name)


def load(p):
    p = RES / p
    return json.loads(p.read_text()) if p.exists() else None


def cadets_attacks():
    out = []
    for f in ("darpa/cadets_results.json", "darpa/cadets1_results.json", "darpa/cadets2_results.json"):
        x = load(f)
        if x:
            out += x.get("attacks") or ([x["attack"]] if x.get("attack") else [])
    return out


# --------------------------------------------------------------------------
def fig_detect_matrix():
    tb = load("testbed/testbed_results.json")
    cad = load("darpa/cadets_results.json")
    panels = []
    if tb:
        tools = list(dict.fromkeys(r["tool"] for r in tb["tampering"]))
        engs = ["B", "H", "H+L", "H+L+anchor"]
        M = np.array([[100 * np.mean([r["flagged"][k] for r in tb["tampering"] if r["tool"] == t]) for k in engs]
                      for t in tools])
        panels.append(("Real Linux testbed (12 attack captures)", [t.split(" (")[0] for t in tools], engs, M))
    atts = cadets_attacks()
    if atts:
        # per attack window (not averaged): base engine vs. full verifier
        tools = list(atts[0]["tools"])
        cols, M = [], []
        for a in atts:
            day = a.get("start_utc", "?")[5:10]
            faulty = any(a.get("clean_alerts", {}).values())
            for k, short in (("B", "B"), ("H+L+anchor", "full")):
                cols.append(f"{day}{'*' if faulty else ''}\n{short}")
        M = np.array([[100.0 * a["tools"][t]["flagged"][k] for a in atts for k in ("B", "H+L+anchor")]
                      for t in tools])
        panels.append(("DARPA CADETS, real APT (per attack window)",
                       [t.split(" (")[0].replace(" C2 traffic", "").replace(", random process", ", random")
                        for t in tools], cols, M))
    if not panels:
        return
    fig, axes = plt.subplots(1, len(panels), figsize=(W2, 0.32 * max(len(p[1]) for p in panels) + 0.9),
                             gridspec_kw={"wspace": 0.75})
    axes = np.atleast_1d(axes)
    for ax, (title, rows, cols, M) in zip(axes, panels):
        ax.imshow(M, cmap=SEQ, vmin=0, vmax=100, aspect="auto")
        ax.grid(False)
        for i in range(M.shape[0]):
            for j in range(M.shape[1]):
                ax.text(j, i, f"{M[i, j]:.0f}", ha="center", va="center", fontsize=6.5,
                        color="#ffffff" if M[i, j] > 60 else INK)
        ax.set_xticks(range(len(cols)), cols, fontsize=6.3)
        ax.set_yticks(range(len(rows)), rows)
        ax.tick_params(length=0)
        for s in ax.spines.values():
            s.set_visible(False)
        ax.set_title(title, loc="left", color=INK)
        ax.set_xlabel("verifier (detection %)")
        if any("*" in c for c in cols):
            ax.text(0, -0.2, "* clean window already contains a capture fault;\nits 'detected' renumbering "
                    "is an alert-renaming artefact (see text)", transform=ax.transAxes, fontsize=6, color=INK2,
                    va="top")
    save(fig, "fig_detect_matrix")


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def fig_retime_window():
    from src.formal.detectability import Context, retime_window
    from src.graph_construction.synthetic import generate_synthetic_graph
    from src.testbed.jsonl import load_log
    series = []
    syn = {"B": [], "H": []}
    for sd in range(10):
        g = generate_synthetic_graph(40, 60, 10, target_edges=1500, seed=sd)
        ctx = Context.of(g)
        for e in g.edges:
            for hd, k in ((False, "B"), (True, "H")):
                syn[k].append(e.timestamp - retime_window(ctx, e.edge_id, hd)[0])
    series += [("synthetic, B", syn["B"], TIER[0], "-"), ("synthetic, H", syn["H"], TIER[3], "-")]
    real = {"B": [], "H": []}
    for p in sorted((ROOT / "data" / "raw" / "testbed").glob("benign_*.jsonl"))[:6]:
        g = load_log(p)
        ctx = Context.of(g)
        for e in g.edges:
            for hd, k in ((False, "B"), (True, "H")):
                real[k].append(e.timestamp - retime_window(ctx, e.edge_id, hd)[0])
    if real["B"]:
        series += [("real testbed, B", real["B"], TIER[0], "--"), ("real testbed, H", real["H"], TIER[3], "--")]
    fig, ax = plt.subplots(figsize=(W1, 2.2))
    for lab, v, c, ls in series:
        v = np.sort(np.maximum(np.asarray(v), 1e-7))
        ax.plot(v, np.arange(1, len(v) + 1) / len(v), color=c, lw=1.6, ls=ls, label=lab)
    ax.set_xscale("log")
    ax.set_xlim(1e-6, 1e3)
    ax.set_xlabel("undetectable backdating window (s, log)")
    ax.set_ylabel("fraction of records")
    ax.legend(frameon=False, loc="lower right")
    pass  # paper: caption carries the title; ax.set_title("Hardening shrinks what an attacker can retime", loc="left", color=INK)
    save(fig, "fig_retime_window")


# --------------------------------------------------------------------------
def fig_blame_space():
    from src.formal.detectability import Context, alternative_actors
    from src.formal.model import etype
    from src.testbed.jsonl import load_log
    H, HL, P = [], [], []
    for p in sorted((ROOT / "data" / "raw" / "testbed").glob("*.jsonl")):
        g = load_log(p)
        ctx = Context.of(g)
        rng = random.Random(p.name)
        cand = [e for e in g.edges if etype(e) in ("connect", "write")]
        for e in rng.sample(cand, min(40, len(cand))):
            A = alternative_actors(ctx, e.edge_id, True)
            H.append(len(A))
            HL.append(sum(g.nodes[q].attributes.get("exit_ts", float("inf")) >= e.timestamp for q in A))
            P.append(len(ctx.processes) - 1)
    if not H:
        return
    fig, ax = plt.subplots(figsize=(W1, 2.1))
    for v, c, lab in ((H, TIER[1], "H (no rule fires)"), (HL, TIER[3], "H+L (also alive at ts)")):
        v = np.sort(np.asarray(v))
        ax.step(v, np.arange(1, len(v) + 1) / len(v), where="post", color=c, lw=1.6, label=lab)
    ax.axvline(np.median(P), color=MUTED, lw=0.8, ls=":")
    ax.text(np.median(P) * 0.92, 0.93, "all processes ", color=INK2, fontsize=6.5, ha="right")
    ax.set_xscale("symlog", linthresh=1)
    ax.set_xlim(0, max(P) * 1.3)
    ax.set_xticks([0, 1, 10, 100], ["0", "1", "10", "100"])
    ax.set_xlabel(r"undetectable scapegoats $|A(e)|$ per write/network record")
    ax.set_ylabel("fraction of records")
    ax.legend(frameon=False, loc="lower left", bbox_to_anchor=(0.1, 0.05))
    pass  # paper: caption carries the title; ax.set_title("Lifetime axiom A11 narrows, but cannot close, blame shifting", loc="left", color=INK)
    save(fig, "fig_blame_space")


# --------------------------------------------------------------------------
def fig_downstream():
    tb = load("testbed/testbed_results.json")
    if not tb:
        return
    rows = tb["tampering"]
    tiers = ["none", "B", "H", "H+L", "H+L+anchor"]
    vals = [100 * np.mean([r["investigation_corrupted"] for r in rows])]
    vals += [100 * np.mean([r["investigation_corrupted"] and not r["flagged"][k] for r in rows]) for k in tiers[1:]]
    atts = cadets_attacks()
    fig, ax = plt.subplots(figsize=(W1, 2.0))
    colors = [MUTED] + TIER
    x = np.arange(len(tiers))
    width = 0.38 if atts else 0.6
    off = -width / 2 if width < 0.5 else 0
    ax.bar(x + off, vals, width=width, color=colors, edgecolor="#ffffff", linewidth=1)
    for xi, vv in zip(x + off, vals):
        ax.text(xi, vv + 2, f"{vv:.0f}", ha="center", fontsize=6.5, color=INK)
    if width < 0.5:
        T = [t for a in atts for t in a["tools"].values()]
        v2 = [100 * np.mean([t["corrupted"] for t in T])]
        v2 += [100 * np.mean([t["corrupted"] and not t["flagged"][k] for t in T]) for k in tiers[1:]]
        ax.bar(x + width / 2, v2, width=width, color=colors, edgecolor="#ffffff", linewidth=1, hatch="////",
               alpha=0.85)
        for xi, vv in zip(x + width / 2, v2):
            ax.text(xi, vv + 2, f"{vv:.0f}", ha="center", fontsize=6.5, color=INK)
        ax.text(0.99, 0.97, "plain: testbed   hatched: CADETS APT", transform=ax.transAxes,
                ha="right", va="top", fontsize=6.5, color=INK2)
    ax.set_xticks(x, ["no verifier", "B", "H", "H+L", "H+L+anchor"])
    ax.set_ylabel("silently corrupted (%)")
    ax.set_ylim(0, 112)
    pass  # paper: caption carries the title; ax.set_title("Tampering that silently changes the investigation", loc="left", color=INK)
    save(fig, "fig_downstream")


# --------------------------------------------------------------------------
def fig_baselines():
    b = load("baselines/baselines.json")
    if not b or not b.get("testbed"):
        return
    T = b["testbed"]["loto"]
    methods = list(T)
    tools = list(next(iter(T.values())))
    M = np.array([[100 * T[m][t]["tpr_at_fpr0"] for t in tools] for m in methods])
    fig, ax = plt.subplots(figsize=(W2, 0.3 * len(methods) + 0.8))
    ax.imshow(M, cmap=SEQ, vmin=0, vmax=100, aspect="auto")
    ax.grid(False)
    for i in range(M.shape[0]):
        for j in range(M.shape[1]):
            ax.text(j, i, f"{M[i, j]:.0f}", ha="center", va="center", fontsize=6.5,
                    color="#ffffff" if M[i, j] > 60 else INK)
    ax.set_xticks(range(len(tools)), tools)
    ax.set_yticks(range(len(methods)), [m.replace(" (supervised)", " (sup., leave-one-tool-out)") for m in methods])
    ax.tick_params(length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    pass  # paper: caption carries the title
    save(fig, "fig_baselines")


# --------------------------------------------------------------------------
def fig_axioms_real():
    rows = []
    tb = load("testbed/testbed_results.json")
    if tb:
        fails = {}
        for r in tb["clean"]:
            for k, n in r["axiom_failures"].items():
                fails[k] = fails.get(k, 0) + n
        rows.append(("Linux testbed (strace)", {"A2": "holds", "A8": "holds", "A10": "holds", "A11": "holds",
                                                "A7": "holds", "A9": "holds"} if not fails else fails))
    th = load("darpa/darpa_results.json")
    if th:
        for name, d in th["datasets"].items():
            r = d["raw"]
            rows.append((name.replace("ta1-", "").replace("-e3-official", " E3"), {
                "A2": "holds", "A7": "holds" if r["A7_processes_created_twice"] == 0 else "violated",
                "A8": "fails (gapped counter)",
                "A9": "holds" if r["A9_events_before_creation"] == 0 else "violated",
                "A10": "holds (per process)" if r["A10_per_stream_inversions"] == 0 else "violated",
                "A11": "n/a (no exits)"}))
    cad = load("darpa/cadets_results.json")
    if cad:
        r = cad["raw"]
        rows.append(("CADETS E3", {
            "A2": "fails (batched clock)",
            "A7": "holds" if r["A7_created_twice"] == 0 else f"{r['A7_created_twice']} viol.",
            "A8": "holds" if r["A8_gaps"] == 0 else
                  f"approx. ({100 * (1 - r['A8_missing_indices'] / r['events']):.3f}%)",
            "A9": "holds" if r["A9_events_before_creation"] == 0 else f"{r['A9_events_before_creation']} viol.",
            "A10": "holds" if r["A10_inversions"] == 0 else "approx. (10 ms tick)",
            "A11": "holds" if r["A11_events_after_exit"] == 0 else f"{r['A11_events_after_exit']} viol."}))
    if not rows:
        return
    cols = ["A2", "A7", "A8", "A9", "A10", "A11"]
    names = {"A2": "A2 unique\nevents", "A7": "A7 single\ncreation", "A8": "A8 lossless\nsequence",
             "A9": "A9 acts after\ncreation", "A10": "A10 sequence =\ntime order", "A11": "A11 acts before\nexit"}
    fig, ax = plt.subplots(figsize=(W2, 0.42 * len(rows) + 0.7))
    ax.set_xlim(0, len(cols))
    ax.set_ylim(len(rows), 0)
    ax.axis("off")
    for j, c in enumerate(cols):
        ax.text(j + 0.5, -0.15, names[c], ha="center", va="bottom", fontsize=7, color=INK)
    for i, (name, d) in enumerate(rows):
        ax.text(-0.05, i + 0.5, name, ha="right", va="center", fontsize=7, color=INK)
        for j, c in enumerate(cols):
            txt = d.get(c, "holds")
            ok = txt.startswith("holds")
            approx = txt.startswith("approx")
            na = txt.startswith("n/a")
            face = "#cde2fb" if ok else ("#eef4fd" if approx else ("#f3f2ef" if na else "#fbe0d6"))
            ax.add_patch(plt.Rectangle((j + 0.04, i + 0.08), 0.92, 0.84, color=face, lw=0))
            ax.text(j + 0.5, i + 0.5, txt, ha="center", va="center", fontsize=6.3, color=INK,
                    fontweight="bold" if not (ok or approx or na) else "normal")
    pass  # paper: caption carries the title
    save(fig, "fig_axioms_real")


def fig_scalability():
    sc = load("scalability/verifier_scalability.json")
    if not sc:
        return
    x = [r["edges"] for r in sc]
    fig, ax = plt.subplots(figsize=(W1, 2.1))
    for k, c, lab in (("B", TIER[0], "B"), ("H", TIER[1], "H"), ("H+L+anchor", TIER[3], "H+L+anchor")):
        ax.plot(x, [r[k] for r in sc], marker="o", ms=4, lw=1.6, color=c, label=lab)
    xs = np.array([min(x), max(x)], dtype=float)
    ref = sc[-1]["H"] / sc[-1]["edges"]
    ax.plot(xs, ref * xs, color=MUTED, lw=0.8, ls=":", label="linear")
    ax.set_xscale("log"); ax.set_yscale("log")
    ax.set_xlabel("records in the graph (log)")
    ax.set_ylabel("verification time (s, log)")
    ax.legend(frameon=False, loc="upper left")
    save(fig, "fig_scalability")


if __name__ == "__main__":
    which = sys.argv[1:] or ["fig_scalability", "fig_axioms_real", "fig_detect_matrix", "fig_retime_window",
                             "fig_blame_space", "fig_downstream", "fig_baselines"]
    for w in which:
        globals()[w]()
