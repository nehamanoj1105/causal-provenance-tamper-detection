"""Text overlap between the CONECCT paper and (a) the TOPS manuscript PDF text,
(b) the journal-extension LaTeX sources. Shared 8-word shingles after
normalisation; reports % of the paper's shingles found in each source and the
longest shared passages. Usage: overlap.py paper.tex tops.txt journal_dir"""
import re, sys, pathlib
def norm(s):
    s = re.sub(r"(?<!\\)%.*", " ", s)
    s = re.sub(r"\\(cite|ref|label|input|includegraphics|url|bibliography\w*)\{[^}]*\}", " ", s)
    s = re.sub(r"\\[a-zA-Z]+\*?", " ", s); s = re.sub(r"[^A-Za-z0-9]+", " ", s)
    return s.lower().split()
def sh(w, n=8): return {tuple(w[i:i+n]) for i in range(len(w)-n+1)}
paper = pathlib.Path(sys.argv[1]).read_text()
body = paper.split(r"\begin{abstract}", 1)[1].split(r"\bibliographystyle", 1)[0]
pw = norm(body); P = sh(pw)
srcs = {"TOPS PDF": norm(pathlib.Path(sys.argv[2]).read_text().replace("-\n", "")),
        "journal tex": norm(" ".join(p.read_text() for p in pathlib.Path(sys.argv[3]).glob("*.tex")))}
for name, w in srcs.items():
    S = sh(w); hit = [i for i in range(len(pw)-7) if tuple(pw[i:i+8]) in S]
    print(f"== {name}: {100*len(P & S)/len(P):.1f}% of {len(P)} 8-gram shingles shared")
    runs, cur = [], []
    for i in hit:
        if cur and i == cur[-1] + 1: cur.append(i)
        else:
            if cur: runs.append(cur)
            cur = [i]
    if cur: runs.append(cur)
    runs.sort(key=len, reverse=True)
    for r in runs[:int(sys.argv[4]) if len(sys.argv) > 4 else 15]:
        print(f"  [{len(r)+7} words] " + " ".join(pw[r[0]:r[-1]+8]))
