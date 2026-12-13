"""Held-out profile calibration for CADETS (CONECCT revision, 2026-12-13).
Streams ONE archive and derives its axiom profile with a rule fixed before
looking at any result:  eps_X = 1.25 * (largest timestamp inversion along the
global sequence, over events the verifier maps);  A2 is dropped iff the archive
contains a repeated (ts, op, actor, object) signature within 20,000 mapped events.
The profile derived on archive X is then applied to the OTHER archives
(evaluate_heldout.py). Usage: calibrate_cadets.py ARCHIVE OUT.json"""
import sys, json, tarfile, time, pathlib, collections
ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
import run_cadets as rc

class Cal(rc.Stream):
    def __init__(s):
        super().__init__(25000, 0, 10**12, 10**12)
        s.raw_inv_mag, s.map_inv_mag, s.map_inv_n = [], [], 0
        s.map_max_ts, s.prev_raw_ts = None, None
        s.recent = collections.OrderedDict(); s.dups = 0
    def event(s, d):
        ts = int(rc.v(d.get("timestampNanos")) or 0)
        if s.prev_raw_ts is not None and ts < s.prev_raw_ts:
            s.raw_inv_mag.append(s.prev_raw_ts - ts)
        s.prev_raw_ts = ts
        n0 = s.n_mapped
        super().event(d)
        if s.n_mapped > n0:                     # event was mapped into the graph
            e = s.buf[-1]
            if s.map_max_ts is not None and e[0] < s.map_max_ts:
                s.map_inv_n += 1; s.map_inv_mag.append(s.map_max_ts - e[0])
            s.map_max_ts = e[0] if s.map_max_ts is None else max(s.map_max_ts, e[0])
            if e in s.recent: s.dups += 1
            s.recent[e] = None
            if len(s.recent) > 20000: s.recent.popitem(last=False)

arc, out = sys.argv[1], sys.argv[2]
s, n, t0 = Cal(), 0, time.time()
with tarfile.open(ROOT / arc, "r|gz") as tf:
    for m in tf:
        if not m.isfile(): continue
        for line in tf.extractfile(m):
            try: s.feed(json.loads(line))
            except (json.JSONDecodeError, KeyError, ValueError, TypeError): continue
            n += 1
            if n % 2_000_000 == 0: print(f"{n:,} {time.time()-t0:.0f}s", flush=True)
mx = max(s.map_inv_mag, default=0)
res = {"archive": arc, "records": n, "events": s.n_ev, "mapped": s.n_mapped,
       "raw_inversions": len(s.raw_inv_mag), "raw_inv_max_ms": max(s.raw_inv_mag, default=0) / 1e6,
       "mapped_inversions_vs_running_max": s.map_inv_n, "mapped_inv_max_ms": mx / 1e6,
       "mapped_inv_ms_histogram": dict(collections.Counter(round(x / 1e6, 2) for x in s.map_inv_mag).most_common(10)),
       "duplicate_signatures": s.dups,
       "derived_profile": {"eps_s": 1.25 * mx / 1e9, "A2_dropped": s.dups > 0},
       "runtime_s": time.time() - t0}
pathlib.Path(out).write_text(json.dumps(res, indent=2)); print(json.dumps(res, indent=2))
