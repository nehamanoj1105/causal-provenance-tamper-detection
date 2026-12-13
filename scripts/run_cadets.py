#!/usr/bin/env python3
"""
DARPA TC E3 CADETS (FreeBSD) evaluation -- the capture with a global,
gap-free sequence counter and EXIT records, so the FULL capture model
(A1-A11 incl. A8 losslessness and A11 lifetime) can be tested on real data,
and the real Nginx/Drakon APT (ground truth: TC_Ground_Truth_Report_E3,
s.3.1, 2018-04-06) is the target of the tampering + investigation study.

One streaming pass over the archive (no extraction):
  * raw-stream axiom statistics on ALL events
  * K benign windows + the attack window (around the first IOC hit), each
    W consecutive mapped events, re-indexed by the collector's emission
    order (one global stream, as CADETS' own counter)
Per window: clean verdicts, K0 random poisoning, K2 adaptive.
Attack window: the real-APT investigation under tampering T1-T9.

Outputs: results/darpa/cadets_results.{json,md}
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import statistics as st
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.run_darpa import NT
from src.detection.adaptive_attack import blame_shift, erase_event, erase_process, retime
from src.detection.poisoning_injection import inject_poisoning
from src.detection.rule_engine import (
    alert_keys, default_rule_engine, edge_scores, graph_flagged, hardened_rule_engine, new_alerts,
    sequence_anchors, without_axioms,
)
from src.formal.detectability import Context, alternative_actors, retime_window
from src.formal.edits import Reattribute, Retime, apply_edits, canonicalize, deep_copy
from src.formal.model import check_capture_model, etype
from src.graph_construction.schema import EdgeType, ProvenanceEdge, ProvenanceGraph, ProvenanceNode
from src.testbed.forensics import backtrack

OUT = ROOT / "results" / "darpa"
MAP = {"EVENT_READ": "read", "EVENT_WRITE": "write", "EVENT_EXECUTE": "execute",
       "EVENT_CONNECT": "connect", "EVENT_ACCEPT": "connect", "EVENT_SENDTO": "connect",
       "EVENT_RECVFROM": "connect", "EVENT_SENDMSG": "connect", "EVENT_RECVMSG": "connect",
       "EVENT_FORK": "spawn", "EVENT_CLONE": "spawn", "EVENT_UNLINK": "delete"}
# Ground truth: TC_Ground_Truth_Report_E3_Update.pdf, s.3.1 (04-06), 3.8 (04-11),
# 3.13 (04-12), 3.14 (04-13) -- operator/C2 addresses and dropped files.
IOC_IPS = {"81.49.200.166", "78.205.235.65", "200.36.109.214", "139.123.0.113",
           "152.111.159.139", "154.145.113.18", "154.143.113.18", "61.167.39.128",
           "25.159.96.207", "76.56.184.25", "155.162.39.48", "198.115.236.119",
           "53.158.101.118", "98.15.44.232", "192.113.144.28"}
IOC_PATHS = ("/tmp/vUgefal", "/var/log/devc", "/tmp/grain", "/tmp/tmux-1002", "/tmp/minions",
             "/tmp/font", "/tmp/XIM", "/var/log/netlog", "/var/log/sendmail", "/tmp/main",
             "/tmp/test", "/tmp/pEja72mA", "/tmp/eWq10bVcx", "/tmp/memhelp.so", "/tmp/done.so")
ATTACK_GAP_NS = 6 * 3600 * 10**9   # a new attack window needs a 6 h gap
# Documented attack start times (report times are US Eastern, UTC-4).
import calendar
GT_START_NS = [calendar.timegm(t) * 10**9 for t in (
    (2018, 4, 6, 15, 20, 0), (2018, 4, 11, 19, 8, 0), (2018, 4, 12, 18, 0, 0), (2018, 4, 13, 13, 4, 0))]
GT_BEFORE_NS, GT_AFTER_NS = 3600 * 10**9, 2 * 3600 * 10**9


def v(x):
    if isinstance(x, dict) and len(x) == 1:
        return next(iter(x.values()))
    return x


class Stream:
    def __init__(s, window, n_benign, stride, offset, attack_window=None):
        s.W, s.nb, s.stride, s.offset = window, n_benign, stride, offset
        s.WA = attack_window or window
        s.ids, s.kind, s.label, s.exit_ns, s.fork_ns = {}, {}, {}, {}, {}
        s.forks = collections.Counter()
        s.n_ev = s.n_mapped = 0
        s.last_seq = s.last_ts = None
        s.gaps = s.missing = s.inv = s.dup = 0
        s.a9 = s.a11 = 0
        s.first_ts = None
        s.buf = collections.deque(maxlen=window // 5)
        s.windows, s.cur, s.cur_kind = [], None, None
        s.attack_found = False
        s.last_attack_ns = None

    def iid(s, u):
        u = v(u)
        if not u:
            return -1
        i = s.ids.get(u)
        if i is None:
            i = s.ids[u] = len(s.ids)
        return i

    def feed(s, rec):
        d = rec.get("datum", rec)
        (k, d), = d.items()
        k = k.rsplit(".", 1)[-1]
        if k == "Subject":
            s.kind[s.iid(d["uuid"])] = "process"
        elif k == "FileObject":
            # Unix-domain sockets are endpoints, not files
            s.kind[s.iid(d["uuid"])] = "network" if "SOCKET" in str(d.get("type")) else "file"
        elif k in ("NetFlowObject",):
            i = s.iid(d["uuid"])
            s.kind[i] = "network"
            s.label[i] = f"{v(d.get('remoteAddress'))}:{v(d.get('remotePort'))}"
        elif k in ("SrcSinkObject", "UnnamedPipeObject", "IpcObject"):
            s.kind[s.iid(d["uuid"])] = "file"
        elif k == "Event":
            s.event(d)

    def event(s, d):
        seq, ts = int(v(d.get("sequence"))), int(v(d.get("timestampNanos")) or 0)
        t = d.get("type")
        a, b = s.iid(d.get("subject")), s.iid(d.get("predicateObject"))
        s.n_ev += 1
        if s.first_ts is None:
            s.first_ts = ts
        if s.last_seq is not None:
            if seq == s.last_seq:
                s.dup += 1
            elif seq != s.last_seq + 1:
                s.gaps += 1
                s.missing += max(0, seq - s.last_seq - 1)
            if ts < s.last_ts:
                s.inv += 1
        s.last_seq, s.last_ts = seq, ts
        path = v(d.get("predicateObjectPath"))
        if path and path != "<unknown>" and b >= 0:
            s.label[b] = path
        props = v(d.get("properties")) or {}
        if isinstance(props, dict) and props.get("exec") and a >= 0 and a not in s.label:
            s.label[a] = props["exec"]      # CADETS names processes on events
        if t == "EVENT_EXIT":
            s.exit_ns[a] = ts
        if a in s.exit_ns and ts > s.exit_ns[a] and t != "EVENT_EXIT":
            s.a11 += 1
        if a in s.fork_ns and ts < s.fork_ns[a]:
            s.a9 += 1
        lam = MAP.get(t)
        if lam is None or a < 0 or b < 0:
            return
        if lam == "spawn":
            s.forks[b] += 1
            s.fork_ns.setdefault(b, ts)
        if lam in ("read", "write") and s.kind.get(b) == "network":
            lam = "connect"
        e = (ts, lam, a, b)
        s.n_mapped += 1
        s.buf.append(e)
        # a window may only START on contact with a ground-truth C2 address
        # inside a documented attack period (paths are too generic to trigger)
        ioc = (b in s.label and s.label[b].split(":")[0] in IOC_IPS
               and any(t0 - GT_BEFORE_NS <= ts <= t0 + GT_AFTER_NS for t0 in GT_START_NS))
        if s.cur is not None:
            s.cur.append(e)
            if len(s.cur) >= (s.WA if s.cur_kind == "attack" else s.W):
                s.windows.append((s.cur_kind, s.cur))
                s.cur = None
            return
        if ioc and (s.last_attack_ns is None or ts - s.last_attack_ns > ATTACK_GAP_NS):
            s.attack_found = True
            s.last_attack_ns = ts
            s.cur, s.cur_kind = list(s.buf), "attack"
        elif (s.n_mapped - s.offset) % s.stride == 0 and sum(k == "benign" for k, _ in s.windows) < s.nb \
                and s.n_mapped >= s.offset:
            s.cur, s.cur_kind = [], "benign"


def build(s, evs, base_ns):
    g = ProvenanceGraph()
    for i, (ts, lam, a, b) in enumerate(evs):
        for n in (a, b):
            key = f"n{n}"
            if key not in g.nodes:
                attrs = {}
                if n in s.exit_ns:
                    attrs["exit_ts"] = (s.exit_ns[n] - base_ns) / 1e9
                g.nodes[key] = ProvenanceNode(key, NT[s.kind.get(n, "file")], s.label.get(n, ""), attrs)
        g.edges.append(ProvenanceEdge(f"ev_{i}", f"n{a}", f"n{b}", EdgeType(lam), (ts - base_ns) / 1e9))
    spawned = {e.target_id for e in g.edges if e.edge_type.value == "spawn"}
    roots = frozenset(n for n, x in g.nodes.items() if x.node_type.value == "process" and n not in spawned)
    # exits after the window end are not yet known to a verifier at window end
    end = g.edges[-1].timestamp if g.edges else 0
    for x in g.nodes.values():
        if x.attributes.get("exit_ts", -1) > end:
            x.attributes.pop("exit_ts")
    return g, roots


EPS = 0.0125  # one CADETS clock tick (observed inversions: 10.00-10.01 ms) + margin


def engines(clean, roots):
    """CADETS profile: A2 dropped (coarse, batched timestamps); A10 relaxed by
    one clock tick (epsilon-relaxed capture model, formal model s.2.6)."""
    p = lambda e: without_axioms(e, unique_events=False)
    kw = dict(roots=roots, order_tolerance=EPS)
    return {"B": p(default_rule_engine(roots)), "H": p(hardened_rule_engine(**kw)),
            "H+L": p(hardened_rule_engine(lifetime=True, **kw)),
            "H+L+anchor": p(hardened_rule_engine(sequence_anchors(clean), lifetime=True, **kw))}


def window_eval(g, roots, rng, a):
    eng = engines(g, roots)
    r = {"events": len(g.edges), "processes": sum(x.node_type.value == "process" for x in g.nodes.values())}
    r["clean_axiom_failures"] = check_capture_model(g, roots=roots, lifetime=True, unique_events=False, order_tolerance=EPS).failures
    r["clean_flagged"] = {k: graph_flagged(e, g) for k, e in eng.items()}
    base = {k: alert_keys(e, g) for k, e in eng.items()}
    flag = lambda k, gg: new_alerts(eng[k], base[k], gg)   # differential (capture faults excluded)
    k0 = {}
    for kind, key in (("deletion", "num_deletions"), ("insertion", "num_insertions"),
                      ("reordering", "num_reorderings"), ("dependency_forgery", "num_forgeries")):
        n = dict(num_deletions=0, num_insertions=0, num_reorderings=0, num_forgeries=0)
        n[key] = a.k0
        res = inject_poisoning(deep_copy(g), seed=rng.randint(0, 10**9), **n)
        lab = {x.edge_id for x in res.events}
        present = {x.edge_id for x in res.graph.edges}
        row = {"flagged": {k: flag(k, res.graph) for k in eng}}
        if kind != "deletion":
            for k, e in eng.items():
                hits = set(edge_scores(e, res.graph)) - set(edge_scores(e, g))
                tp, fp = len(hits & lab & present), len(hits - lab)
                fn = len((lab & present) - hits)
                p = tp / (tp + fp) if tp + fp else 0.0
                rc = tp / (tp + fn) if tp + fn else 0.0
                row[k] = {"f1": 2 * p * rc / (p + rc) if p + rc else 0.0, "precision": p, "recall": rc}
        k0[kind] = row
    r["K0"] = k0
    ctx = Context.of(g)
    ctx.unique_events = False
    ctx.order_tolerance = EPS
    sample = rng.sample(g.edges, min(a.sample, len(g.edges)))
    ev = lambda gg: {k: not flag(k, gg) for k in eng}
    r["K2_G1_erase"] = {}
    for cap in ("C1", "C2", "C3"):
        rows = [ev(canonicalize(apply_edits(g, p.edits))) if p.feasible else {k: False for k in eng}
                for p in (erase_event(ctx, e.edge_id, cap, rng) for e in sample)]
        r["K2_G1_erase"][cap] = {k: sum(x[k] for x in rows) / len(rows) for k in eng}
    alts, shifted, alive_alts = [], [], []
    for e in sample:
        A = alternative_actors(ctx, e.edge_id, True)
        AL = [q for q in A if g.nodes[q].attributes.get("exit_ts", float("inf")) >= e.timestamp]
        alts.append(len(A)); alive_alts.append(len(AL))
        if AL:
            shifted.append(ev(apply_edits(g, blame_shift(ctx, e.edge_id, rng.choice(AL)).edits)))
    r["K2_G3"] = {"alt_median": st.median(alts), "alive_alt_median": st.median(alive_alts),
                  "evasion": {k: sum(x[k] for x in shifted) / len(shifted) for k in eng} if shifted else None}
    back = {k: [] for k in ("B", "H")}
    for e in sample:
        for hd, k in ((False, "B"), (True, "H")):
            back[k].append(e.timestamp - retime_window(ctx, e.edge_id, hd)[0])
    r["K2_G4_backdate_median_s"] = {k: st.median(x) for k, x in back.items()}
    return r


def attack_study(g, roots, s, rng):
    """Real-APT investigation under tampering (graph-level versions of T1-T9)."""
    ioc_nodes = {n for n, x in g.nodes.items()
                 if x.label.split(":")[0] in IOC_IPS or x.label.startswith(IOC_PATHS)}
    seeds = {e.source_id for e in g.edges if e.target_id in ioc_nodes}
    kids = collections.defaultdict(list)
    for e in g.edges:
        if etype(e) == "spawn":
            kids[e.source_id].append(e.target_id)
    # Daemons whose compromise FAILED per the ground-truth report (sshd injection
    # failed on every attempt): they touched attacker infrastructure, but their
    # later children are ordinary sessions, so they are not expanded.
    no_expand = {n for n in seeds if g.nodes[n].label in ("sshd",)}
    attack, stack = set(), list(seeds)
    while stack:
        p = stack.pop()
        if p not in attack:
            attack.add(p)
            if p not in no_expand:
                stack.extend(kids.get(p, ()))
    poi_labels = {g.nodes[n].label for n in ioc_nodes if g.nodes[n].node_type.value == "network"}
    pois = lambda gg: {n for n, x in gg.nodes.items() if x.label in poi_labels}

    def investigate(gg):
        up = backtrack(gg, pois(gg))
        return {p for p in up if p in attack}, {e.source_id for e in gg.edges
                                                 if e.target_id in pois(gg) and e.source_id not in attack}

    base_found, _ = investigate(g)
    eng = engines(g, roots)
    base_alerts = {k: alert_keys(e, g) for k, e in eng.items()}
    ctx = Context.of(g)
    ctx.unique_events = False
    ctx.order_tolerance = EPS
    att_edges = [e for e in g.edges if e.source_id in attack]
    io_edges = [e for e in att_edges if e.target_id in pois(g)]
    tools = {}

    def wipe(gg):
        return apply_edits(gg, [Delete(e.edge_id) for e in att_edges])
    from src.formal.edits import Delete
    tools["T1 wipe attack events (C1)"] = lambda: apply_edits(g, [Delete(e.edge_id) for e in att_edges])
    first = min((i for i, e in enumerate(g.edges) if e.source_id in attack or e.target_id in attack), default=len(g.edges))

    def trunc():
        gg = deep_copy(g)
        gg.edges = gg.edges[:first]
        used = {e.source_id for e in gg.edges} | {e.target_id for e in gg.edges}
        gg.nodes = {k: x for k, x in gg.nodes.items() if k in used or k in roots}
        return gg
    tools["T4b consistent truncation (C4)"] = trunc
    tools["T5 timestomp C2 traffic (C3)"] = lambda: apply_edits(g, [Retime(e.edge_id, e.timestamp - 3600) for e in io_edges])
    benign = [p for p in ctx.processes if p not in attack]
    tools["T6 blame C2 traffic, random process (C3)"] = lambda: apply_edits(
        g, [Reattribute(e.edge_id, rng.choice(benign)) for e in io_edges])

    def erase(strategy):
        gg = g
        order = sorted(attack, key=lambda p: -len(kids.get(p, ())))
        for p in order:
            if p in gg.nodes:
                c = Context.of(gg)
                pl = erase_process(c, p, strategy, rng)
                if pl.feasible:
                    gg = apply_edits(gg, pl.edits)
        return canonicalize(gg)
    tools["T7 erase APT, substitute (K2)"] = lambda: erase("substitute")
    tools["T8 erase APT, renumber (K2)"] = lambda: erase("renumber")

    def blame_alive():
        ed = []
        for e in io_edges:
            A = [q for q in alternative_actors(ctx, e.edge_id, True) if q not in attack
                 and g.nodes[q].attributes.get("exit_ts", float("inf")) >= e.timestamp]
            talk = {x.source_id for x in g.edges if etype(x) == "connect" and x.timestamp <= e.timestamp}
            pref = [q for q in A if q in talk] or A
            if pref:
                ed.append(Reattribute(e.edge_id, rng.choice(pref)))
        return apply_edits(g, ed)
    tools["T9 blame C2 traffic, alive actor (K2)"] = blame_alive
    rows = {}
    for name, fn in tools.items():
        gg = fn()
        found, blamed = investigate(gg)
        corrupted = found != base_found or bool(blamed)
        fl = {k: new_alerts(e, base_alerts[k], gg) for k, e in eng.items()}
        rows[name] = {"flagged": fl, "corrupted": corrupted, "attack_found": len(found),
                      "benign_blamed": len(blamed),
                      "in_M": check_capture_model(gg, roots=roots, lifetime=True, unique_events=False, order_tolerance=EPS).in_model}
    return {"attack_processes": len(attack), "attack_found_clean": len(base_found),
            "ioc_nodes": len(ioc_nodes), "attack_labels": sorted({g.nodes[p].label for p in attack})[:20],
            "clean_flagged": {k: graph_flagged(e, g) for k, e in eng.items()},
            "clean_alerts": {k: len(v) for k, v in base_alerts.items()}, "tools": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", default="data/raw/e3/ta1-cadets-e3-official.json.tar.gz")
    ap.add_argument("--window", type=int, default=25000)
    ap.add_argument("--attack-window", type=int, default=60000)
    ap.add_argument("--benign", type=int, default=6)
    ap.add_argument("--stride", type=int, default=700_000)
    ap.add_argument("--offset", type=int, default=250_000)
    ap.add_argument("--k0", type=int, default=25)
    ap.add_argument("--sample", type=int, default=30)
    ap.add_argument("--max-records", type=int, default=0)
    ap.add_argument("--out", default="cadets_results")
    a = ap.parse_args()
    t0 = time.time()
    s = Stream(a.window, a.benign, a.stride, a.offset, a.attack_window)
    n = 0
    with tarfile.open(ROOT / a.archive, "r|gz") as tf:
        for m in tf:
            if not m.isfile():
                continue
            for line in tf.extractfile(m):
                try:
                    s.feed(json.loads(line))
                except (json.JSONDecodeError, KeyError, ValueError, TypeError):
                    continue
                n += 1
                if n % 2_000_000 == 0:
                    print(f"{n:,} records, {s.n_ev:,} events, windows {[k for k, _ in s.windows]}, "
                          f"{time.time() - t0:.0f}s", flush=True)
                if a.max_records and n >= a.max_records:
                    break
            if a.max_records and n >= a.max_records:
                break
    if s.cur is not None and len(s.cur) > a.window // 2:
        s.windows.append((s.cur_kind, s.cur))
    raw = {"records": n, "events": s.n_ev, "mapped_events": s.n_mapped, "entities": len(s.kind),
           "A8_gaps": s.gaps, "A8_missing_indices": s.missing, "A1_duplicate_seq": s.dup,
           "A10_inversions": s.inv, "A9_events_before_creation": s.a9, "A11_events_after_exit": s.a11,
           "A7_created_twice": sum(1 for c in s.forks.values() if c > 1),
           "span_hours": (s.last_ts - s.first_ts) / 3.6e12 if s.first_ts else 0}
    print("raw", raw, flush=True)
    base = s.first_ts
    res = {"config": vars(a), "raw": raw, "windows": [], "attack": None, "attacks": []}
    for i, (kind, evs) in enumerate(s.windows):
        g, roots = build(s, evs, base)
        rng = random.Random(7 + i)
        tw = time.time()
        wr = window_eval(g, roots, rng, a)
        wr["kind"] = kind
        if kind == "attack":
            st_ = attack_study(g, roots, s, rng)
            st_["start_utc"] = time.strftime("%Y-%m-%d %H:%M", time.gmtime((evs[0][0]) / 1e9))
            res["attacks"].append(st_)
            res["attack"] = res["attacks"][0]
        res["windows"].append(wr)
        print(f"window {i} ({kind}): {time.time() - tw:.0f}s clean={wr['clean_flagged']}", flush=True)
    res["runtime_s"] = time.time() - t0
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{a.out}.json").write_text(json.dumps(res, indent=2, default=str))
    write_md(res, a.out)
    print((OUT / f"{a.out}.md").read_text())


def write_md(res, out="cadets_results"):
    m = lambda xs: f"{100 * st.mean(xs):.1f}" if xs else "–"
    r, W = res["raw"], res["windows"]
    engs = list(W[0]["clean_flagged"]) if W else []
    L = ["# DARPA TC E3 CADETS (generated by scripts/run_cadets.py)", "",
         f"{r['records']:,} records, {r['events']:,} events ({r['span_hours']:.1f} h), "
         f"{r['mapped_events']:,} mapped; {len(W)} windows of {res['config']['window']:,} events "
         f"({sum(w['kind'] == 'attack' for w in W)} attack).", "",
         "## Capture axioms on the raw stream (Corollary 1)", "", "| Property | Value |", "|---|---|",
         f"| A8 gaps in the global sequence | {r['A8_gaps']:,} (missing indices {r['A8_missing_indices']:,}) |",
         f"| A1 duplicate sequence numbers | {r['A1_duplicate_seq']:,} |",
         f"| A10 time inversions along the sequence | {r['A10_inversions']:,} |",
         f"| A9 events before actor creation | {r['A9_events_before_creation']:,} |",
         f"| A11 events after actor exit | {r['A11_events_after_exit']:,} |",
         f"| A7 processes created twice | {r['A7_created_twice']:,} |", "",
         "## Clean windows", "", "| Engine | Flagged |", "|---|---|"]
    for k in engs:
        L.append(f"| {k} | {sum(w['clean_flagged'][k] for w in W)} / {len(W)} |")
    fails = collections.Counter()
    for w in W:
        fails.update(w["clean_axiom_failures"])
    L += ["", f"Axiom failures on clean windows: {dict(fails) or 'none'}", "",
          "## K0 random poisoning — graph-level detection (%) / edge F1 (%)", "",
          "| Attack | " + " | ".join(engs) + " |", "|---|" + "---|" * len(engs)]
    for kind in ("deletion", "insertion", "reordering", "dependency_forgery"):
        cells = []
        for k in engs:
            d = m([w["K0"][kind]["flagged"][k] for w in W])
            f = m([w["K0"][kind][k]["f1"] for w in W]) if kind != "deletion" else "–"
            cells.append(f"{d} / {f}")
        L.append(f"| {kind} | " + " | ".join(cells) + " |")
    L += ["", "## K2 adaptive — evasion (%)", "", "| Goal | " + " | ".join(engs) + " |", "|---|" + "---|" * len(engs)]
    for cap, lab in (("C1", "G1 delete only"), ("C2", "G1 substitute"), ("C3", "G1 delete+renumber")):
        L.append(f"| {lab} | " + " | ".join(m([w['K2_G1_erase'][cap][k] for w in W]) for k in engs) + " |")
    g3 = [w["K2_G3"]["evasion"] for w in W if w["K2_G3"]["evasion"]]
    L.append("| G3 blame (alive actor) | " + " | ".join(m([x[k] for x in g3]) for k in engs) + " |")
    L += ["", f"- |A(e)| median: {st.median(w['K2_G3']['alt_median'] for w in W):.0f}; alive: "
          f"{st.median(w['K2_G3']['alive_alt_median'] for w in W):.0f} (of median "
          f"{st.median(w['processes'] for w in W):.0f} processes)",
          f"- Median undetectable backdate: B {1e3 * st.median(w['K2_G4_backdate_median_s']['B'] for w in W):.2f} ms, "
          f"H {1e3 * st.median(w['K2_G4_backdate_median_s']['H'] for w in W):.2f} ms", ""]
    for A in res.get("attacks") or ([res["attack"]] if res.get("attack") else []):
        L += [f"## Real APT (window starting {A.get('start_utc', '?')} UTC) — investigation under tampering", "",
              f"Attack processes: {A['attack_processes']} (found by clean backtracking from the C2 endpoints: "
              f"{A['attack_found_clean']}); clean window flagged: {A['clean_flagged']}", "",
              "| Tool | " + " | ".join(engs) + " | In M | Investigation corrupted | Silent under H+L+anchor |",
              "|---|" + "---|" * len(engs) + "---|---|---|"]
        for t, x in A["tools"].items():
            L.append(f"| {t} | " + " | ".join("✓" if x['flagged'][k] else "✗" for k in engs)
                     + f" | {'yes' if x['in_M'] else 'no'} | {'yes' if x['corrupted'] else 'no'} | "
                     f"{'yes' if x['corrupted'] and not x['flagged']['H+L+anchor'] else 'no'} |")
        L += ["", f"Attack process labels: {A['attack_labels']}", ""]
    L += ["", f"Runtime: {res['runtime_s']:.0f} s"]
    (OUT / f"{out}.md").write_text("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
