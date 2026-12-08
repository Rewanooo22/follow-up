"""Reliability of Understanding.confidence and needs_human_review vs. exact label-set correctness. Measured, any split."""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.understanding.engine import Engine, EngineConfig
from app.understanding.providers import OnnxE5Embedder
split = sys.argv[1]
emb = OnnxE5Embedder(os.path.expanduser("~/models/e5s"), "model_qint8_avx512_vnni.onnx", "e5s")
eng = Engine(emb, EngineConfig(internal_domains=("amko.example",), staff_addresses=("sales@amko.example","support@amko.example","accounts@amko.example")))
rows = []
for l in open(os.path.join(os.path.dirname(__file__), "dataset.jsonl")):
    c = json.loads(l)
    if c["split"] not in split.split(","): continue
    u = eng.analyze(c["thread"], c["known"], None)
    tl = set() if "excluded" in c["truth"]["flags"] else set(c["truth"]["labels"]); pl = {x.label for x in u.labels} if not u.excluded else set()
    rows.append((u.confidence, u.needs_human_review, pl == tl))
n = len(rows); print("n", n, "exact-correct", sum(r[2] for r in rows))
for lo, hi in [(0, .5), (.5, .7), (.7, .85), (.85, 1.01)]:
    b = [r for r in rows if lo <= r[0] < hi]
    print(f"conf [{lo},{hi}) n={len(b)} correct={sum(r[2] for r in b)}")
f = [r for r in rows if r[1]]; nf = [r for r in rows if not r[1]]
print("flagged for review", len(f), "of which wrong", sum(not r[2] for r in f), "| not flagged", len(nf), "wrong among them", sum(not r[2] for r in nf))
print("Brier (confidence vs exact-correct):", round(sum((r[0] - r[2]) ** 2 for r in rows) / n, 3))
