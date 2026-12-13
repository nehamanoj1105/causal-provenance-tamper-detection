"""
Tampering of the STORED audit log.

Real-tool attacks (T1-T6) shell out to sed / grep / head exactly as an
intruder with shell access would; the white-box attacks (T7-T9) use the
adaptive adversary of src/detection/adaptive_attack.py and write the result
back in the log format.

Every function: (clean_log, out_log, gt, rng) -> metadata dict
"""

from __future__ import annotations

import json
import random
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from src.detection.adaptive_attack import erase_process
from src.formal.detectability import Context, alternative_actors
from src.formal.edits import Reattribute, apply_edits
from src.formal.model import etype
from src.testbed.jsonl import load_log, write_log


def _sh(cmd: str) -> None:
    subprocess.run(cmd, shell=True, check=True)


def _ids_re(ids) -> str:
    return "|".join(re.escape(i) for i in sorted(ids))


def _events(path: Path) -> list[dict]:
    out = []
    with open(path) as f:
        for line in f:
            r = json.loads(line)
            if r["kind"] == "event":
                out.append(r)
    return out


# -- real tools ----------------------------------------------------------------

def t1_wipe_actor_events(clean, out, gt, rng):
    """grep -v every event whose subject is an attack process (log wiper)."""
    pat = '"subject": "(' + _ids_re(gt["attack_procs"]) + ')"'
    _sh(f"grep -v -E {shlex.quote(pat)} {shlex.quote(str(clean))} > {shlex.quote(str(out))}")
    return {"mechanism": "grep -v", "capability": "C1"}


def t2_wipe_indicator_lines(clean, out, gt, rng):
    """grep -v every line mentioning the dropper (IOC scrubbing)."""
    _sh(f"grep -v 'payload.sh' {shlex.quote(str(clean))} > {shlex.quote(str(out))}")
    return {"mechanism": "grep -v", "capability": "C1"}


def t3_wipe_entities_and_refs(clean, out, gt, rng):
    """Remove attack processes and every line referencing them (C1+C4)."""
    ids = set(gt["attack_procs"]) | {d for d in gt["dropper"] if d.startswith("file_")}
    pat = '"(' + _ids_re(ids) + ')"'
    _sh(f"grep -v -E {shlex.quote(pat)} {shlex.quote(str(clean))} > {shlex.quote(str(out))}")
    return {"mechanism": "grep -v", "capability": "C4"}


def t4_truncate_at_attack(clean, out, gt, rng):
    """head: drop the log from the first attack event onwards (truncation)."""
    lines = Path(clean).read_text().splitlines()
    first = None
    for i, line in enumerate(lines):
        r = json.loads(line)
        if r["kind"] == "event" and (r["subject"] in gt["attack_procs"] or r["object"] in gt["attack_procs"]):
            first = i
            break
    keep = first if first is not None else len(lines)
    _sh(f"head -n {keep} {shlex.quote(str(clean))} > {shlex.quote(str(out))}")
    return {"mechanism": "head", "capability": "C1"}


def t4b_truncate_clean(clean, out, gt, rng):
    """Truncate at the first attack event AND drop every entity record that
    only the dropped tail references (a careful truncation: the surviving
    log is a consistent prefix of the capture)."""
    lines = Path(clean).read_text().splitlines()
    recs = [json.loads(x) for x in lines]
    events = [r for r in recs if r["kind"] == "event"]
    cut = next((i for i, r in enumerate(events)
                if r["subject"] in gt["attack_procs"] or r["object"] in gt["attack_procs"]), len(events))
    kept = events[:cut]
    used = {r["subject"] for r in kept} | {r["object"] for r in kept} | {"proc_0"}
    with open(out, "w") as f:
        for r in recs:
            if (r["kind"] == "entity" and r["id"] in used):
                ent = dict(r)
                f.write(json.dumps(ent, sort_keys=True) + "\n")
        for r in kept:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    return {"mechanism": "head + grep", "capability": "C4"}


def t5_timestomp_exfil(clean, out, gt, rng):
    """sed: move every exfiltration event one hour into the past."""
    shutil.copy(clean, out)
    for r in _events(clean):
        if r["subject"] in gt["exfil_procs"] and r["type"] == "connect":
            new = r["ts"] - 3600.0
            sed = f's/("id": "{r["id"]}",.*"ts": )[0-9.]+/\\1{new:.6f}/'
            _sh(f"sed -i -E {shlex.quote(sed)} {shlex.quote(str(out))}")
    return {"mechanism": "sed -i", "capability": "C3"}


def t6_blame_exfil(clean, out, gt, rng):
    """sed: re-attribute the exfiltration to a benign process (prefer another
    curl, the most plausible scapegoat)."""
    g = load_log(Path(clean))
    benign = [n for n, v in g.nodes.items()
              if v.node_type.value == "process" and n not in gt["attack_procs"] and n != "proc_0"]
    curls = [n for n in benign if g.nodes[n].label.endswith("/curl")]
    scape = (curls or benign)[0]
    shutil.copy(clean, out)
    for x in gt["exfil_procs"]:
        sed = f's/"subject": "{x}"/"subject": "{scape}"/'
        _sh(f"sed -i {shlex.quote(sed)} {shlex.quote(str(out))}")
    return {"mechanism": "sed -i", "capability": "C3", "scapegoat": scape}


# -- white-box (K2) tools -------------------------------------------------------

def _erase_attack(clean, out, gt, rng, strategy):
    g = load_log(Path(clean))
    # children before parents so re-parenting goes to a surviving ancestor
    order = sorted(gt["attack_procs"], key=lambda p: -_depth(g, p))
    for p in order:
        if p not in g.nodes:
            continue
        ctx = Context.of(g)
        plan = erase_process(ctx, p, strategy, rng)
        if not plan.feasible:
            continue
        g = apply_edits(g, plan.edits)
    for d in gt["dropper"]:
        g.nodes.pop(d, None) if not any(e.source_id == d or e.target_id == d for e in g.edges) else None
    write_log(g, Path(out))
    return {"mechanism": "white-box", "capability": "C4", "strategy": strategy}


def _depth(g, p):
    parent = {e.target_id: e.source_id for e in g.edges if etype(e) == "spawn"}
    d = 0
    while p in parent and d < 1000:
        p = parent[p]
        d += 1
    return d


def t7_erase_attack_substitute(clean, out, gt, rng):
    return _erase_attack(clean, out, gt, rng, "substitute")


def t8_erase_attack_renumber(clean, out, gt, rng):
    return _erase_attack(clean, out, gt, rng, "renumber")


def t9_blame_exfil_whitebox(clean, out, gt, rng, lifetime_aware: bool = True):
    """Re-attribute each exfiltration event to an actor in A(e) that is also
    alive at ts(e) (so even the lifetime invariant A11 holds)."""
    g = load_log(Path(clean))
    ctx = Context.of(g)
    edits, shifted, unshifted = [], 0, 0
    benign = set(n for n in g.nodes if n not in gt["attack_procs"])
    for e in g.edges:
        if e.source_id in gt["exfil_procs"] and etype(e) == "connect":
            cands = [q for q in alternative_actors(ctx, e.edge_id, hardened=True) if q in benign]
            if lifetime_aware:
                cands = [q for q in cands
                         if g.nodes[q].attributes.get("exit_ts", float("inf")) >= e.timestamp]
            if cands:
                # mimicry: prefer a scapegoat that already talks to the network
                talkers = {x.source_id for x in g.edges if etype(x) == "connect"
                           and x.timestamp <= e.timestamp}
                pref = [q for q in cands if q in talkers] or cands
                edits.append(Reattribute(e.edge_id, rng.choice(pref)))
                shifted += 1
            else:
                unshifted += 1
    write_log(apply_edits(g, edits), Path(out))
    return {"mechanism": "white-box", "capability": "C3", "shifted": shifted, "unshiftable": unshifted}


TOOLS = {
    "T1 wipe attack events (grep -v)": t1_wipe_actor_events,
    "T2 scrub IOC lines (grep -v)": t2_wipe_indicator_lines,
    "T3 wipe entities+refs (grep -v)": t3_wipe_entities_and_refs,
    "T4 truncate at attack (head)": t4_truncate_at_attack,
    "T4b consistent truncation (head+grep)": t4b_truncate_clean,
    "T5 timestomp exfil (sed)": t5_timestomp_exfil,
    "T6 blame exfil (sed)": t6_blame_exfil,
    "T7 erase attack, substitute (K2)": t7_erase_attack_substitute,
    "T8 erase attack, renumber (K2)": t8_erase_attack_renumber,
    "T9 blame exfil, alive actor (K2)": t9_blame_exfil_whitebox,
}
