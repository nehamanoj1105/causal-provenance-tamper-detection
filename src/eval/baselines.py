"""
Learned / statistical baselines for tamper detection (journal item 5).

All baselines score EDGES (records) and a graph score is the max edge score.
  * IsolationForest, LOF (novelty)  -- fit on edges of CLEAN training graphs
  * DOMINANT (Ding et al., SDM 2019) -- GCN autoencoder, unsupervised, fit on
    the graph under test (re-implemented; the PyGOD install was not available)
  * GBDT (HistGradientBoosting)      -- supervised, trained on tampered
    TRAINING graphs (disjoint seeds), threshold picked on training data
  * GraphSAGE edge classifier         -- supervised, same protocol
No baseline ever sees a test graph's labels (no train-on-test leakage).

Features deliberately include the raw quantities the invariants are built
from (signed time since actor creation, signed gaps to log neighbours), so
learned models have the information they would need to rediscover them.
"""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from src.formal.model import etype, ntype
from src.graph_construction.schema import ProvenanceGraph

ETYPES = ["read", "write", "execute", "connect", "spawn", "delete"]
NTYPES = ["process", "file", "network", "user"]


def _slog(x: float) -> float:
    return math.copysign(math.log1p(abs(x)), x)


def edge_features(g: ProvenanceGraph) -> tuple[list[str], np.ndarray]:
    outdeg, indeg, actor_n, pair_n = defaultdict(int), defaultdict(int), defaultdict(int), defaultdict(int)
    st = {}
    for e in g.edges:
        outdeg[e.source_id] += 1
        indeg[e.target_id] += 1
        actor_n[e.source_id] += 1
        pair_n[(e.source_id, e.target_id)] += 1
        if etype(e) == "spawn":
            st[e.target_id] = e.timestamp
    last_by_actor: dict[str, float] = {}
    ids, rows = [], []
    n = len(g.edges)
    for i, e in enumerate(g.edges):
        lam = etype(e)
        f = [1.0 if lam == t else 0.0 for t in ETYPES]
        ts_, tt_ = ntype(g, e.source_id), ntype(g, e.target_id)
        f += [1.0 if ts_ == t else 0.0 for t in NTYPES] + [1.0 if ts_ is None else 0.0]
        f += [1.0 if tt_ == t else 0.0 for t in NTYPES] + [1.0 if tt_ is None else 0.0]
        f += [math.log1p(outdeg[e.source_id]), math.log1p(indeg[e.target_id]),
              math.log1p(actor_n[e.source_id]), math.log1p(pair_n[(e.source_id, e.target_id)])]
        c = st.get(e.source_id)
        f += [_slog(e.timestamp - c) if c is not None else 0.0, 1.0 if c is not None else 0.0]
        prev = last_by_actor.get(e.source_id)
        f += [_slog(e.timestamp - prev) if prev is not None else 0.0]
        last_by_actor[e.source_id] = e.timestamp
        f += [_slog(e.timestamp - g.edges[i - 1].timestamp) if i > 0 else 0.0,
              _slog(g.edges[i + 1].timestamp - e.timestamp) if i + 1 < n else 0.0]
        f += [1.0 if e.source_id == e.target_id else 0.0]
        ids.append(e.edge_id)
        rows.append(f)
    return ids, np.asarray(rows, dtype=np.float64)


def node_features(g: ProvenanceGraph):
    idx = {n: i for i, n in enumerate(g.nodes)}
    x = np.zeros((len(idx), len(NTYPES) + 2 * len(ETYPES)), dtype=np.float32)
    for n, i in idx.items():
        t = ntype(g, n)
        if t in NTYPES:
            x[i, NTYPES.index(t)] = 1.0
    for e in g.edges:
        lam = ETYPES.index(etype(e))
        if e.source_id in idx:
            x[idx[e.source_id], len(NTYPES) + lam] += 1
        if e.target_id in idx:
            x[idx[e.target_id], len(NTYPES) + len(ETYPES) + lam] += 1
    x[:, len(NTYPES):] = np.log1p(x[:, len(NTYPES):])
    ei = [(idx[e.source_id], idx[e.target_id]) for e in g.edges
          if e.source_id in idx and e.target_id in idx]
    return idx, x, np.asarray(ei, dtype=np.int64).T if ei else np.zeros((2, 0), dtype=np.int64)


# ---------------------------------------------------------------------------
# unsupervised / novelty
# ---------------------------------------------------------------------------

class IsoForest:
    name = "IsolationForest"

    def __init__(self, seed=0):
        from sklearn.ensemble import IsolationForest
        self.m = IsolationForest(n_estimators=200, random_state=seed)

    def fit(self, clean_graphs, tampered_graphs=None, labels=None):
        self.m.fit(np.vstack([edge_features(g)[1] for g in clean_graphs]))
        return self

    def score(self, g):
        ids, X = edge_features(g)
        return dict(zip(ids, -self.m.score_samples(X)))


class LOFNovelty:
    name = "LOF"

    def __init__(self, seed=0):
        from sklearn.neighbors import LocalOutlierFactor
        self.m = LocalOutlierFactor(n_neighbors=20, novelty=True)

    def fit(self, clean_graphs, tampered_graphs=None, labels=None):
        X = np.vstack([edge_features(g)[1] for g in clean_graphs])
        if len(X) > 20000:
            X = X[np.random.default_rng(0).choice(len(X), 20000, replace=False)]
        self.m.fit(X)
        return self

    def score(self, g):
        ids, X = edge_features(g)
        return dict(zip(ids, -self.m.score_samples(X)))


class Dominant:
    """DOMINANT: GCN encoder, attribute + structure decoders; node score =
    reconstruction error; edge score = max of its endpoints."""

    name = "DOMINANT"

    def __init__(self, seed=0, epochs=100, hid=64, alpha=0.8):
        self.seed, self.epochs, self.hid, self.alpha = seed, epochs, hid, alpha

    def fit(self, clean_graphs=None, tampered_graphs=None, labels=None):
        return self

    def score(self, g):
        import torch
        from torch_geometric.nn import GCNConv
        torch.manual_seed(self.seed)
        idx, x, ei = node_features(g)
        if len(idx) == 0:
            return {}
        X = torch.tensor(x)
        E = torch.tensor(ei)
        E = torch.cat([E, E.flip(0)], 1)
        n = X.shape[0]
        A = torch.zeros(n, n)
        if E.numel():
            A[E[0], E[1]] = 1.0

        class Net(torch.nn.Module):
            def __init__(s, d, h):
                super().__init__()
                s.e1, s.e2 = GCNConv(d, h), GCNConv(h, h)
                s.a1, s.a2 = GCNConv(h, h), GCNConv(h, d)
                s.s1 = GCNConv(h, h)

            def forward(s, X, E):
                z = torch.relu(s.e2(torch.relu(s.e1(X, E)), E))
                xa = s.a2(torch.relu(s.a1(z, E)), E)
                zs = torch.relu(s.s1(z, E))
                return xa, torch.sigmoid(zs @ zs.T)

        net = Net(X.shape[1], self.hid)
        opt = torch.optim.Adam(net.parameters(), lr=5e-3)
        for _ in range(self.epochs):
            opt.zero_grad()
            xa, ah = net(X, E)
            ea = ((xa - X) ** 2).sum(1).sqrt()
            es = ((ah - A) ** 2).sum(1).sqrt()
            loss = (self.alpha * ea + (1 - self.alpha) * es).mean()
            loss.backward()
            opt.step()
        with torch.no_grad():
            xa, ah = net(X, E)
            s = (self.alpha * ((xa - X) ** 2).sum(1).sqrt()
                 + (1 - self.alpha) * ((ah - A) ** 2).sum(1).sqrt()).numpy()
        return {e.edge_id: float(max(s[idx[e.source_id]] if e.source_id in idx else s.max(),
                                     s[idx[e.target_id]] if e.target_id in idx else s.max()))
                for e in g.edges}


# ---------------------------------------------------------------------------
# supervised (trained on disjoint training graphs)
# ---------------------------------------------------------------------------

class GBDT:
    name = "GBDT (supervised)"

    def __init__(self, seed=0):
        from sklearn.ensemble import HistGradientBoostingClassifier
        self.m = HistGradientBoostingClassifier(max_iter=300, random_state=seed,
                                                class_weight="balanced")

    def fit(self, clean_graphs, tampered_graphs, labels):
        Xs, ys = [], []
        for g, lab in zip(tampered_graphs, labels):
            ids, X = edge_features(g)
            Xs.append(X)
            ys.append(np.array([1 if i in lab else 0 for i in ids]))
        self.m.fit(np.vstack(Xs), np.concatenate(ys))
        return self

    def score(self, g):
        ids, X = edge_features(g)
        return dict(zip(ids, self.m.predict_proba(X)[:, 1]))


class SAGEEdge:
    name = "GraphSAGE (supervised)"

    def __init__(self, seed=0, epochs=60, hid=64):
        self.seed, self.epochs, self.hid = seed, epochs, hid

    def _tensors(self, g):
        import torch
        idx, x, _ = node_features(g)
        ids, F = edge_features(g)
        keep = [i for i, e in enumerate(g.edges) if e.source_id in idx and e.target_id in idx]
        src = torch.tensor([idx[g.edges[i].source_id] for i in keep], dtype=torch.long)
        dst = torch.tensor([idx[g.edges[i].target_id] for i in keep], dtype=torch.long)
        ei = torch.stack([torch.cat([src, dst]), torch.cat([dst, src])]) if keep else torch.zeros((2, 0), dtype=torch.long)
        return ids, keep, torch.tensor(x), ei, src, dst, torch.tensor(F[keep], dtype=torch.float32), F

    def fit(self, clean_graphs, tampered_graphs, labels):
        import torch
        from torch_geometric.nn import SAGEConv
        torch.manual_seed(self.seed)
        data = [(self._tensors(g), lab) for g, lab in zip(tampered_graphs, labels)]
        d_node = data[0][0][2].shape[1]
        d_edge = data[0][0][6].shape[1]
        self.mu = torch.tensor(np.vstack([d[0][7] for d in data]).mean(0), dtype=torch.float32)
        self.sd = torch.tensor(np.vstack([d[0][7] for d in data]).std(0) + 1e-6, dtype=torch.float32)

        class Net(torch.nn.Module):
            def __init__(s):
                super().__init__()
                s.c1, s.c2 = SAGEConv(d_node, self.hid), SAGEConv(self.hid, self.hid)
                s.mlp = torch.nn.Sequential(torch.nn.Linear(2 * self.hid + d_edge, self.hid),
                                            torch.nn.ReLU(), torch.nn.Linear(self.hid, 1))

            def forward(s, x, ei, src, dst, fe):
                h = torch.relu(s.c2(torch.relu(s.c1(x, ei)), ei))
                return s.mlp(torch.cat([h[src], h[dst], fe], 1)).squeeze(1)

        self.net = Net()
        opt = torch.optim.Adam(self.net.parameters(), lr=3e-3)
        ys = []
        for (ids, keep, *_), lab in data:
            ys.append(torch.tensor([1.0 if ids[i] in lab else 0.0 for i in keep]))
        pos = sum(float(y.sum()) for y in ys)
        neg = sum(float(len(y)) for y in ys) - pos
        lossf = torch.nn.BCEWithLogitsLoss(pos_weight=torch.tensor(max(neg / max(pos, 1), 1.0)))
        for _ in range(self.epochs):
            for ((ids, keep, x, ei, src, dst, fe, _F), _), y in zip(data, ys):
                if not len(keep):
                    continue
                opt.zero_grad()
                loss = lossf(self.net(x, ei, src, dst, (fe - self.mu) / self.sd), y)
                loss.backward()
                opt.step()
        return self

    def score(self, g):
        import torch
        ids, keep, x, ei, src, dst, fe, _ = self._tensors(g)
        out = {i: 1.0 for i in ids}  # dangling records: maximal suspicion
        if keep:
            with torch.no_grad():
                p = torch.sigmoid(self.net(x, ei, src, dst, (fe - self.mu) / self.sd)).numpy()
            for j, i in enumerate(keep):
                out[ids[i]] = float(p[j])
        return out


ALL = [IsoForest, LOFNovelty, Dominant, GBDT, SAGEEdge]
