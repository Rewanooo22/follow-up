"""Probe a local LLM served by llama.cpp on loopback with the same safety prompt and schema the engine uses.
Measures per email: JSON validity, grounding of the evidence quote (verbatim substring), label overlap with ground truth, latency.
usage: python benchmark/llm_probe.py --host 127.0.0.1:8080 --model NAME --n 8 --out file.json"""
import argparse, json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.understanding.providers import LlamaCppLLM
from app.understanding.safety import SYSTEM_PROMPT
from app.understanding.schema import LABELS
from app.understanding.text import split_message, normalize
from app.understanding.validate import validate_llm_output
ap = argparse.ArgumentParser(); ap.add_argument("--host", default="127.0.0.1:8080"); ap.add_argument("--model", default="llm"); ap.add_argument("--n", type=int, default=8); ap.add_argument("--out"); ap.add_argument("--split", default="test")
a = ap.parse_args()
schema = {"type": "object", "additionalProperties": False, "properties": {"wants": {"type": ["string", "null"]}, "what_happened": {"type": ["string", "null"]}, "action_required": {"type": ["string", "null"]}, "labels": {"type": "array", "items": {"type": "string", "enum": list(LABELS)}}, "evidence_quote": {"type": ["string", "null"]}}, "required": ["wants", "what_happened", "action_required", "labels", "evidence_quote"]}
llm = LlamaCppLLM(a.model, a.host, retries=0)
cases = [json.loads(l) for l in open(os.path.join(os.path.dirname(__file__), "dataset.jsonl"))]
cases = [c for c in cases if c["split"] == a.split and "excluded" not in c["truth"]["flags"]]
# a balanced sample: every third case so English, Arabic and mixed are all present
cases = cases[::max(1, len(cases) // a.n)][:a.n]
rows = []
for c in cases:
    last = [m for m in c["thread"] if m["from"] not in ("sales@amko.example",)][-1]
    text = normalize(split_message(last["body"], last["subject"])["new"])
    t = time.time(); ok = False; ground = None; labs = []; err = None
    try:
        out = llm.complete_json(SYSTEM_PROMPT, "<<<EMAIL>>>\n" + text[:3000] + "\n<<<END>>>", schema)
        ok, clean, notes = validate_llm_output(out, text); labs = out.get("labels", [])
        q = out.get("evidence_quote"); ground = (q in text) if q else None
    except Exception as e:
        err = type(e).__name__
    tl = set(c["truth"]["labels"]); pl = set(labs)
    rows.append({"id": c["id"], "lang": c["language"], "secs": round(time.time() - t, 1), "json_ok": err is None, "grounded_ok": ok, "quote_verbatim": ground, "labels": sorted(pl), "truth": sorted(tl), "hit": len(pl & tl), "pred": len(pl), "true": len(tl), "error": err})
    print(rows[-1], flush=True)
tp = sum(r["hit"] for r in rows); P = tp / max(1, sum(r["pred"] for r in rows)); R = tp / max(1, sum(r["true"] for r in rows))
summ = {"model": a.model, "n": len(rows), "json_valid": sum(r["json_ok"] for r in rows) / len(rows), "quote_verbatim_rate": sum(1 for r in rows if r["quote_verbatim"]) / len(rows),
        "label_P": round(P, 3), "label_R": round(R, 3), "label_F1": round(2 * P * R / (P + R), 3) if P + R else 0, "mean_secs": round(sum(r["secs"] for r in rows) / len(rows), 1)}
print(json.dumps(summ))
if a.out: json.dump({"summary": summ, "rows": rows}, open(a.out, "w"), indent=1, ensure_ascii=False)
