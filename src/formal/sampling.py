"""
Random single-edit sampler used to validate Theorem 2 against the engine.

The mixture deliberately mixes naive edits (as in poisoning_injection) with
boundary-probing ones (small retime shifts, ids just inside/outside a
stream's extent, timestamps near creation times) so every clause of the
theorem is exercised in both directions.
"""

from __future__ import annotations

import random

from src.formal.detectability import Context
from src.formal.edits import Delete, Edit, Insert, Reattribute, Retime
from src.formal.model import etype, seq

EDGE_TYPES = ["read", "write", "execute", "connect", "spawn", "delete"]


def random_edit(ctx: Context, rng: random.Random) -> Edit:
    g = ctx.graph
    edges = g.edges
    nodes = list(g.nodes)
    kind = rng.choice(["delete", "insert", "retime", "reattribute"])
    e = rng.choice(edges)

    if kind == "delete":
        return Delete(e.edge_id)

    if kind == "retime":
        mode = rng.random()
        if mode < 0.4:
            ts = e.timestamp + rng.uniform(-50.0, 50.0)
        elif mode < 0.8:
            ts = e.timestamp + rng.uniform(-2.0, 2.0)
        elif mode < 0.9:
            ts = e.timestamp + rng.uniform(-0.05, 0.05)
        else:
            ts = -abs(rng.uniform(0, 10))
        return Retime(e.edge_id, ts)

    if kind == "reattribute":
        pool = ctx.processes if rng.random() < 0.8 else nodes
        return Reattribute(e.edge_id, rng.choice(pool))

    # insert
    lam = rng.choice(EDGE_TYPES)
    if rng.random() < 0.7:
        s = rng.choice(ctx.processes)
    else:
        s = rng.choice(nodes)
    t = rng.choice(nodes)
    ts_all = [x.timestamp for x in edges]
    mode = rng.random()
    if mode < 0.5:
        ts = rng.uniform(min(ts_all), max(ts_all))
    elif mode < 0.8:
        ts = max(ts_all) + rng.uniform(0.0, 5.0)
    else:
        ts = rng.choice(ts_all) + rng.uniform(-0.5, 0.5)
    prefixes = list(ctx.stream)
    r = rng.random()
    if r < 0.15:
        eid = rng.choice(edges).edge_id  # collision
    elif r < 0.35:
        eid = f"forged_{rng.randint(0, 3)}"  # fresh stream
    elif r < 0.5:
        eid = f"uuid-{rng.getrandbits(40):x}"  # no sequence index
    else:
        pfx = rng.choice(prefixes)
        lo, hi = ctx.extent(pfx)
        k = rng.choice([lo - 1, hi + 1, hi + 2, lo - 2, hi + rng.randint(3, 50)])
        if k < 0:
            k = hi + 1
        eid = f"{pfx}{k}"
    return Insert(eid, s, t, lam, ts)
