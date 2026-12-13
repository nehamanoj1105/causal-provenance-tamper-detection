"""Explain the T6 42%/33% mismatch: Table testbed uses all 12 attack captures,
Table baselines uses the 6 held-out captures (index >= tb_train=6)."""
import json
d = json.load(open('results/testbed/testbed_results.json'))
b = json.load(open('results/baselines/baselines.json'))
t6 = [r for r in d['tampering'] if r['tool'].startswith('T6')]
for r in t6: print(r['capture'], r['flagged'])
for name, rows in [('all 12', t6), ('held-out idx>=6', [r for r in t6 if int(r['capture'].split('_')[1]) >= b['config']['tb_train']])]:
    for eng in ('B', 'H'):
        k = sum(r['flagged'][eng] for r in rows)
        print(f"{name}: {eng} {k}/{len(rows)} = {100*k/len(rows):.1f}%")
print('baselines tb_train =', b['config']['tb_train'])
