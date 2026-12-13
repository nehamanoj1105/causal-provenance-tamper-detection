"""Held-out CADETS evaluation (CONECCT revision). Re-runs scripts/run_cadets.py
on TARGET archive with the SAME arguments as the logged run, except that the
profile (eps, A2) comes from calibrate_cadets.py on a DIFFERENT archive.
Usage: evaluate_heldout.py CALIB.json LOGGED_RESULT.json OUTNAME"""
import sys, json, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
import run_cadets as rc
cal = json.loads(pathlib.Path(sys.argv[1]).read_text())
logged = json.loads(pathlib.Path(sys.argv[2]).read_text())["config"]
assert cal["archive"] != logged["archive"], "calibration and target archive must differ"
assert cal["derived_profile"]["A2_dropped"], "run_cadets.py hard-codes A2 off; a profile with A2 on needs a code change"
rc.EPS = cal["derived_profile"]["eps_s"]
rc.OUT = ROOT / "final_manuscripts/conecct/results/heldout"
print(f"target {logged['archive']}  calibrated on {cal['archive']}  eps={rc.EPS*1e3:.4f} ms", flush=True)
argv = ["run_cadets.py"]
for k, v in logged.items():
    if k == "out": v = sys.argv[3]
    argv += [f"--{k.replace('_','-')}", str(v)]
sys.argv = argv; rc.main()
