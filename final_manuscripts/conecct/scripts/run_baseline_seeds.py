"""Seed sweep for the baselines (CONECCT revision, 2026-12-13).
Runs scripts/run_baselines.py unchanged except: (i) the model seed is --seed S,
(ii) every synthetic data seed (train/test graphs, K0/K2 poisoning) is offset by
100000*S, so each run uses disjoint synthetic data, and (iii) output goes to
final_manuscripts/conecct/results/baselines_seeds/seed_S/ (the logged results
in results/baselines/ are not touched). Usage: python3 run_baseline_seeds.py S"""
import sys, pathlib, runpy
ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
S = int(sys.argv[1])
import run_baselines as rb
OFF = 100000 * S
_gen, _k0, _k2 = rb.generate_synthetic_graph, rb.k0, rb.k2
rb.generate_synthetic_graph = lambda *a, seed=0, **k: _gen(*a, seed=seed + OFF, **k)
rb.k0 = lambda g, seed, *a, **k: _k0(g, seed + OFF, *a, **k)
rb.k2 = lambda g, kind, seed: _k2(g, kind, seed + OFF)
rb.OUT = ROOT / "final_manuscripts/conecct/results/baselines_seeds" / f"seed_{S}"
sys.argv = ["run_baselines.py", "--seed", str(S)]
rb.main()
