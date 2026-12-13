"""Tests for the real-capture testbed pieces that do not need strace."""

import random

from src.detection.rule_engine import LifetimeRule, graph_flagged, hardened_rule_engine
from src.formal.edits import Reattribute, apply_edits, canonicalize, deep_copy
from src.formal.model import check_capture_model
from src.graph_construction.synthetic import generate_synthetic_graph
from src.testbed.collector import Collector
from src.testbed.forensics import backtrack
from src.testbed.jsonl import load_log, write_log

TRACE = """\
100 1.000000 execve("/usr/bin/sh", [...], 0x1 /* 1 vars */) = 0 <0.000100>
100 1.000200 read(3</usr/lib/libc.so.6>, ""..., 832) = 832 <0.000010>
100 1.000300 vfork( <unfinished ...>
101 1.000350 execve("/usr/bin/cat", [...], 0x1 /* 1 vars */ <unfinished ...>
100 1.000400 <... vfork resumed>) = 101 <0.000100>
101 1.000500 <... execve resumed>) = 0 <0.000150>
101 1.000600 read(3</etc/hostname>, ""..., 4096) = 7 <0.000005>
101 1.000700 write(1</tmp/o.txt>, ""..., 7) = 7 <0.000005>
101 1.000710 openat(AT_FDCWD</tmp>, "/nope", O_RDONLY) = -1 ENOENT (No such file) <0.000003>
101 1.000800 connect(4<TCP:[127.0.0.1:5000->127.0.0.1:80]>, {sa_family=AF_INET}, 16) = 0 <0.000020>
101 1.000900 +++ exited with 0 +++
100 1.001000 unlink("/tmp/o.txt") = 0 <0.000010>
100 1.001100 +++ exited with 0 +++
"""


def _collect(tmp_path):
    c = Collector()
    for line in TRACE.splitlines():
        c.feed(line)
    import json
    p = tmp_path / "log.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in c.records()) + "\n")
    return load_log(p), p


def test_collector_semantics(tmp_path):
    g, _ = _collect(tmp_path)
    types = [e.edge_type.value for e in g.edges]
    assert types == ["execute", "read", "spawn", "execute", "read", "write", "connect", "delete"]
    spawn = g.edges[2]
    assert spawn.source_id == "proc_0" and spawn.timestamp == 1.0003  # creation at clone ENTRY
    assert g.nodes["proc_101"].attributes["exit_ts"] == 1.0009
    assert check_capture_model(g, lifetime=True).in_model
    assert not graph_flagged(hardened_rule_engine(lifetime=True), g)


def test_lifetime_rule_catches_dead_scapegoat(tmp_path):
    g, _ = _collect(tmp_path)
    last = g.edges[-1]  # unlink by proc_0 at 1.0010, after proc_101 exited
    g2 = apply_edits(g, [Reattribute(last.edge_id, "proc_101")])
    assert not LifetimeRule().check(g2).passed
    assert graph_flagged(hardened_rule_engine(lifetime=True), g2)


def test_log_roundtrip_and_canonical_order(tmp_path):
    g, _ = _collect(tmp_path)
    out = tmp_path / "rt.jsonl"
    write_log(g, out)
    g2 = load_log(out)
    assert [e.edge_id for e in g2.edges] == [e.edge_id for e in g.edges]
    s = generate_synthetic_graph(10, 10, 2, target_edges=80, seed=0)
    assert [e.edge_id for e in canonicalize(deep_copy(s)).edges] == [e.edge_id for e in s.edges]


def test_backtrack_follows_information_flow(tmp_path):
    g, _ = _collect(tmp_path)
    net = next(n for n, v in g.nodes.items() if v.node_type.value == "network")
    up = backtrack(g, {net})
    assert "proc_101" in up and "proc_0" in up
    hostname = next(n for n, v in g.nodes.items() if v.label == "/etc/hostname")
    assert hostname in up
