# Code release for "Causal Consistency as a Defense" (CONECCT submission)

- Verifier (base B, hardened H, lifetime rule, sequence anchors): `src/detection/rule_engine.py`
- Capture model and theorem predicates (Thm 2 / Thm 4 checks): `src/formal/`
- White-box adaptive adversary: `src/detection/adaptive_attack.py`, `scripts/run_adaptive.py`
- Linux testbed collector and tamper tools T1-T9 (+T4b): `src/testbed/`, `scripts/run_testbed.py`
- DARPA TC E3 readers and experiments: `src/graph_construction/cdm_*.py`, `scripts/run_darpa.py`, `scripts/run_cadets.py`
- Baselines (IsolationForest, LOF, DOMINANT, GBDT, GraphSAGE): `src/eval/baselines.py`, `scripts/run_baselines.py`
- Revision scripts (seed sweep, held-out CADETS profile, overlap, macros): `final_manuscripts/conecct/scripts/`
- Full proofs of all theorems: `docs/proofs/full_proofs.pdf`

DARPA TC E3 data: public release of the DARPA Transparent Computing program (not redistributed here).
The testbed captures are not included in this release.
