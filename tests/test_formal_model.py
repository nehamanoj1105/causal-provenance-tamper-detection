"""Tests for the journal-extension formal model (Theorems 1, 2, 4; Prop. 5)."""

import random

import pytest

from src.detection.adaptive_attack import blame_shift, erase_event, erase_process, retime
from src.detection.rule_engine import (
    GlobalSequenceMonotonicityRule, ParentCoverageRule, SequenceAnchorRule, UniqueParentRule,
    default_rule_engine, graph_flagged, hardened_rule_engine, sequence_anchors,
)
from src.formal.detectability import Context, alternative_actors, predict, retime_window
from src.formal.edits import Delete, Insert, Retime, apply_edits
from src.formal.model import ROOTS, check_capture_model, in_capture_model
from src.formal.sampling import random_edit
from src.graph_construction.synthetic import generate_synthetic_graph


def _g(seed=0, edges=250):
    return generate_synthetic_graph(20, 25, 5, target_edges=edges, seed=seed)


@pytest.fixture(scope="module")
def graphs():
    return [_g(s) for s in range(3)]


def test_default_engine_unchanged():
    assert len(default_rule_engine().rules) == 15
    assert len(hardened_rule_engine().rules) == 18


def test_theorem1_soundness(graphs):
    for g in graphs:
        assert check_capture_model(g).in_model
        assert not graph_flagged(default_rule_engine(), g)
        assert not graph_flagged(hardened_rule_engine(), g)
        assert not graph_flagged(hardened_rule_engine(sequence_anchors(g)), g)


def test_theorem2_prediction_matches_engine(graphs):
    base, hard = default_rule_engine(), hardened_rule_engine()
    for i, g in enumerate(graphs):
        ctx, rng = Context.of(g), random.Random(10 + i)
        for _ in range(400):
            ed = random_edit(ctx, rng)
            g2 = apply_edits(g, [ed])
            assert predict(ctx, ed, False)[0] == graph_flagged(base, g2), ed
            assert predict(ctx, ed, True)[0] == graph_flagged(hard, g2), ed


def test_theorem4_hardened_accepts_exactly_M(graphs):
    hard = hardened_rule_engine()
    rng = random.Random(7)
    for g in graphs:
        for _ in range(60):
            g2 = g
            for _ in range(rng.randint(1, 5)):
                g2 = apply_edits(g2, [random_edit(Context.of(g2), rng)])
            assert graph_flagged(hard, g2) == (not in_capture_model(g2))


def test_apply_edits_does_not_mutate(graphs):
    g = graphs[0]
    before = [(e.edge_id, e.source_id, e.timestamp) for e in g.edges]
    e = g.edges[5]
    apply_edits(g, [Retime(e.edge_id, 0.0), Delete(g.edges[6].edge_id)])
    assert [(x.edge_id, x.source_id, x.timestamp) for x in g.edges] == before


def test_hardening_rules_unit(graphs):
    g = graphs[0]
    spawn = next(e for e in g.edges if e.edge_type.value == "spawn")
    second = apply_edits(g, [Insert("x_1", "proc_0", spawn.target_id, "spawn", spawn.timestamp - 0.0001)])
    assert not UniqueParentRule().check(second).passed
    child = spawn.target_id
    orphan = apply_edits(g, [Delete(spawn.edge_id)])
    assert any(v.node_id == child for v in ParentCoverageRule().check(orphan).violations)
    # cross-source time inversion is invisible to the per-source rule but not the global one
    ctx = Context.of(g)
    lo, hi = retime_window(ctx, g.edges[-10].edge_id, hardened=False)
    lo_h, hi_h = retime_window(ctx, g.edges[-10].edge_id, hardened=True)
    assert lo <= lo_h and hi_h <= hi
    assert GlobalSequenceMonotonicityRule().check(g).passed
    assert SequenceAnchorRule(sequence_anchors(g)).check(g).passed


def test_prop5_constructions_land_in_M(graphs):
    g = graphs[1]
    ctx, rng = Context.of(g), random.Random(3)
    hard, anch = hardened_rule_engine(), hardened_rule_engine(sequence_anchors(g))
    # G2: erase a process by orphan re-parenting + compaction -> in M, but anchors catch it
    p = next(n for n in ctx.processes if n not in ROOTS and
             sum(e.source_id == n for e in g.edges) >= 2)
    plan = erase_process(ctx, p, "renumber", rng)
    g2 = apply_edits(g, plan.edits)
    assert p not in g2.nodes and in_capture_model(g2)
    assert not graph_flagged(hard, g2) and graph_flagged(anch, g2)
    # G2 with substitution survives anchors too
    g3 = apply_edits(g, erase_process(ctx, p, "substitute", rng).edits)
    assert in_capture_model(g3) and not graph_flagged(anch, g3)
    # G3: blame shift to an alternative actor is in M
    e = next(x for x in g.edges if x.edge_type.value == "write")
    alts = alternative_actors(ctx, e.edge_id, hardened=True)
    assert alts
    assert in_capture_model(apply_edits(g, blame_shift(ctx, e.edge_id, alts[0]).edits))
    # G4: clamped retime is never detected
    for x in g.edges[:40]:
        assert not graph_flagged(hard, apply_edits(g, retime(ctx, x.edge_id, -50.0, True).edits))
    # G1: delete-only of an interior event is always detected
    interior = g.edges[len(g.edges) // 2]
    assert graph_flagged(default_rule_engine(), apply_edits(g, erase_event(ctx, interior.edge_id, "C1", rng).edits))
