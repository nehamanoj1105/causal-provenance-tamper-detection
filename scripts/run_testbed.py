#!/usr/bin/env python3
"""
Journal items 4 + 6: real-capture testbed, real tampering tools, downstream
forensic investigation.

  1. capture N benign and N attack runs under strace (real Linux workloads)
  2. Corollary 1: axiom failures / alerts on every UNTAMPERED capture
  3. apply tampering tools T1-T9 to the stored log of every attack capture
  4. verify with B, H, H+L (lifetime) and H+L+anchor
  5. run the backtracking investigation from the exfiltration endpoint and
     classify each (capture, tool, engine) as flagged / silent-corrupted /
     silent-harmless

Outputs: results/testbed/testbed_results.{json,md}; logs in data/raw/testbed/
Usage:   python3 scripts/run_testbed.py [--runs 12] [--reuse]
"""

from __future__ import annotations

import argparse
import json
import random
import statistics as st
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.detection.rule_engine import (
    default_rule_engine, graph_flagged, hardened_rule_engine, sequence_anchors,
)
from src.formal.detectability import Context, alternative_actors
from src.formal.model import check_capture_model, etype
from src.testbed.capture import capture
from src.testbed.forensics import attack_ground_truth, investigate, poi_labels
from src.testbed.jsonl import load_log
from src.testbed.tamper_tools import TOOLS

DATA = ROOT / "data" / "raw" / "testbed"
OUT = ROOT / "results" / "testbed"


def engines_for(clean):
    return {
        "B": default_rule_engine(),
        "H": hardened_rule_engine(),
        "H+L": hardened_rule_engine(lifetime=True),
        "H+L+anchor": hardened_rule_engine(sequence_anchors(clean), lifetime=True),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=12)
    ap.add_argument("--reuse", action="store_true", help="reuse existing captures")
    a = ap.parse_args()
    t0 = time.time()
    caps = []
    for mode in ("benign", "attack"):
        for s in range(a.runs):
            log = DATA / f"{mode}_{s:02d}.jsonl"
            if a.reuse and log.exists():
                caps.append({"name": log.stem, "log": str(log)})
            else:
                caps.append(capture(mode, s, DATA))
            print("captured", caps[-1]["name"], flush=True)

    # ---- Corollary 1 on untampered captures --------------------------------
    clean_rows = []
    for c in caps:
        g = load_log(Path(c["log"]))
        rep = check_capture_model(g, lifetime=True)
        eng = engines_for(g)
        clean_rows.append({
            "name": c["name"], "events": len(g.edges), "entities": len(g.nodes),
            "processes": sum(n.node_type.value == "process" for n in g.nodes.values()),
            "axiom_failures": rep.failures,
            "flagged": {k: graph_flagged(e, g) for k, e in eng.items()},
        })

    # ---- tampering campaign -------------------------------------------------
    rows = []
    blame = []
    for c in caps:
        if not c["name"].startswith("attack"):
            continue
        clean_path = Path(c["log"])
        g0 = load_log(clean_path)
        gt = attack_ground_truth(g0)
        if not gt["pois"]:
            print("WARN no exfil POI in", c["name"])
            continue
        labels = poi_labels(g0, gt["pois"])
        base_inv = investigate(g0, labels, gt)
        eng = engines_for(g0)
        # blame-shift space on real data (with / without lifetime)
        ctx = Context.of(g0)
        for e in g0.edges:
            if e.source_id in gt["exfil_procs"] and etype(e) == "connect":
                alts = [q for q in alternative_actors(ctx, e.edge_id, True) if q not in gt["attack_procs"]]
                alive = [q for q in alts if g0.nodes[q].attributes.get("exit_ts", float("inf")) >= e.timestamp]
                blame.append({"capture": c["name"], "processes": len(ctx.processes),
                              "A_e": len(alts), "A_e_alive": len(alive)})
        rng = random.Random(hash(c["name"]) & 0xFFFF)
        for tname, fn in TOOLS.items():
            out = DATA / "tampered" / f"{c['name']}__{tname.split()[0]}.jsonl"
            out.parent.mkdir(parents=True, exist_ok=True)
            meta = fn(clean_path, out, gt, rng)
            g1 = load_log(out)
            inv = investigate(g1, labels, gt)
            changed = (inv["attack_recall"] < base_inv["attack_recall"] - 1e-9
                       or inv["root_cause_found"] != base_inv["root_cause_found"]
                       or inv["blamed_benign_actors"] > base_inv["blamed_benign_actors"]
                       or inv["poi_found"] != base_inv["poi_found"])
            rows.append({
                "capture": c["name"], "tool": tname, **meta,
                "records_before": len(g0.edges), "records_after": len(g1.edges),
                "in_M": check_capture_model(g1, lifetime=True).in_model,
                "flagged": {k: graph_flagged(e, g1) for k, e in eng.items()},
                "investigation": inv, "investigation_clean": base_inv,
                "investigation_corrupted": changed,
            })
        print("tampered", c["name"], flush=True)

    out = {"runs": a.runs, "runtime_s": time.time() - t0, "clean": clean_rows,
           "tampering": rows, "blame_space": blame}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "testbed_results.json").write_text(json.dumps(out, indent=2, default=str))
    write_md(out)
    print((OUT / "testbed_results.md").read_text())


def pct(xs):
    return f"{100 * sum(xs) / len(xs):.1f}" if xs else "–"


def write_md(out):
    clean, rows = out["clean"], out["tampering"]
    engs = ["B", "H", "H+L", "H+L+anchor"]
    L = ["# Real-capture testbed (generated by scripts/run_testbed.py)", "",
         f"{len(clean)} untampered strace captures ({out['runs']} benign + {out['runs']} attack runs); "
         f"events per capture: median {st.median(r['events'] for r in clean):.0f} "
         f"(min {min(r['events'] for r in clean)}, max {max(r['events'] for r in clean)}); "
         f"processes per capture: median {st.median(r['processes'] for r in clean):.0f}.", "",
         "## Untampered captures (Corollary 1)", "",
         "| Engine | Captures flagged |", "|---|---|"]
    for k in engs:
        L.append(f"| {k} | {sum(r['flagged'][k] for r in clean)} / {len(clean)} |")
    fails = {}
    for r in clean:
        for ax, n in r["axiom_failures"].items():
            fails[ax] = fails.get(ax, 0) + n
    L += ["", f"Axiom violations across all untampered captures: {fails or 'none'}", "",
          "## Tampering of the stored log — detection rate (%)", "",
          "| Tool | Capability | " + " | ".join(engs) + " | Result in M (%) | Investigation corrupted (%) |",
          "|---|---|" + "---|" * len(engs) + "---|---|"]
    tools = list(dict.fromkeys(r["tool"] for r in rows))
    for t in tools:
        rr = [r for r in rows if r["tool"] == t]
        L.append(f"| {t} | {rr[0]['capability']} | " + " | ".join(pct([r['flagged'][k] for r in rr]) for k in engs)
                 + f" | {pct([r['in_M'] for r in rr])} | {pct([r['investigation_corrupted'] for r in rr])} |")
    L += ["", "## Downstream: silent corruption of the investigation (%)", "",
          "A tampering *silently corrupts* the investigation if it changes the backtracking result "
          "(attack recall, root cause, or a benign actor blamed) **and** the verifier raises no alert.", "",
          "| Tool | No verifier | " + " | ".join(engs) + " |", "|---|---|" + "---|" * len(engs)]
    for t in tools:
        rr = [r for r in rows if r["tool"] == t]
        L.append(f"| {t} | {pct([r['investigation_corrupted'] for r in rr])} | "
                 + " | ".join(pct([r['investigation_corrupted'] and not r['flagged'][k] for r in rr]) for k in engs) + " |")
    allr = rows
    L.append(f"| **all tools** | {pct([r['investigation_corrupted'] for r in allr])} | "
             + " | ".join(pct([r['investigation_corrupted'] and not r['flagged'][k] for r in allr]) for k in engs) + " |")
    b = out["blame_space"]
    if b:
        L += ["", "## Blame-shift space on real captures (exfiltration events)", "",
              f"- candidate processes per capture: median {st.median(x['processes'] for x in b):.0f}",
              f"- |A(e)| (no rule fires, H): median {st.median(x['A_e'] for x in b):.0f}",
              f"- |A(e)| also alive at ts(e) (H+L): median {st.median(x['A_e_alive'] for x in b):.0f}",
              f"- events with no lifetime-consistent scapegoat: {pct([x['A_e_alive'] == 0 for x in b])} %"]
    L += ["", f"Runtime: {out['runtime_s']:.0f} s"]
    (OUT / "testbed_results.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
