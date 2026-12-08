"""One-command benchmark of candidate LOCAL models on the project's SYNTHETIC email benchmark. Runs on the machine you run it on.
Everything talks to Ollama on 127.0.0.1 only. No email content leaves the machine (and all content is synthetic anyway).
It records what it measures on YOUR hardware; it assumes nothing about it. Result: benchmark/results/PC_RESULTS_<time>.json

  python benchmark/laptop_benchmark.py               # asks before downloading anything
  python benchmark/laptop_benchmark.py --yes         # no questions
  python benchmark/laptop_benchmark.py --llms qwen3:4b --embedders bge-m3 --n 20     # smaller/faster run
"""
import argparse, json, os, platform, shutil, statistics, subprocess, sys, time, urllib.request, urllib.error
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from app.understanding.providers import _assert_loopback  # noqa: E402
from app.understanding.safety import SYSTEM_PROMPT  # noqa: E402
from app.understanding.schema import LABELS  # noqa: E402
from app.understanding.text import normalize, split_message  # noqa: E402
from app.understanding.validate import validate_llm_output  # noqa: E402

# name -> (download size as listed on ollama.com/library, upstream licence from the Hugging Face model card, checked 2026-12-01)
LLMS = {"qwen3:4b": ("2.5 GB", "Apache-2.0"), "qwen3:8b": ("5.2 GB", "Apache-2.0"), "phi4-mini": ("2.5 GB", "MIT"), "mistral:7b": ("4.4 GB", "Apache-2.0")}
EMBEDDERS = {"bge-m3": ("1.2 GB", "MIT"), "qwen3-embedding:0.6b": ("size not verified; tag not verified, a failed pull is recorded and skipped", "Apache-2.0")}

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="127.0.0.1:11434"); ap.add_argument("--llms", default=",".join(LLMS)); ap.add_argument("--embedders", default=",".join(EMBEDDERS))
ap.add_argument("--n", type=int, default=40, help="emails per LLM (balanced over en/ar/mixed); embedders always use the full test+hold sets")
ap.add_argument("--yes", action="store_true"); ap.add_argument("--no-pull", action="store_true", help="only use models already installed")
ap.add_argument("--timeout", type=int, default=300, help="seconds per LLM call"); a = ap.parse_args()
try: _assert_loopback(a.host)
except ValueError as e: print("Refused:", e); sys.exit(3)
os.environ["FU_OLLAMA_HOST"] = a.host
BASE = f"http://{a.host}"
OUT = os.path.join(ROOT, "benchmark", "results"); os.makedirs(OUT, exist_ok=True)
stamp = time.strftime("%Y%m%d-%H%M%S")
result = {"started": stamp, "script": "laptop_benchmark.py v1", "measured_on": "the machine that ran this script (hardware below, as reported by the OS)", "models": {}, "notes": []}

def hw():
    h = {"os": platform.platform(), "python": platform.python_version(), "cpu_logical": os.cpu_count(), "machine": platform.machine()}
    try:
        if os.name == "nt":
            import ctypes
            class M(ctypes.Structure): _fields_ = [("l", ctypes.c_ulong), ("m", ctypes.c_ulong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong), ("tpf", ctypes.c_ulonglong), ("apf", ctypes.c_ulonglong), ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
            m = M(); m.l = ctypes.sizeof(M); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)); h["ram_gb"] = round(m.tp / 2**30, 1)
        else:
            h["ram_gb"] = round(int(open("/proc/meminfo").readline().split()[1]) / 2**20, 1)
    except Exception: h["ram_gb"] = "unknown"
    if shutil.which("nvidia-smi"):
        try: h["gpu"] = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception: h["gpu"] = "nvidia-smi failed"
    else: h["gpu"] = "none detected by this script (Ollama may still use another GPU; not checked)"
    return h
result["hardware"] = hw()

def call(path, body=None, timeout=30):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read().decode())

try: tags = call("/api/tags"); installed = {m["name"] for m in tags.get("models", [])}
except Exception as e:
    print("Ollama is not answering on", a.host, "(", type(e).__name__, ").\nInstall it from https://ollama.com/download, start it, then run this again."); sys.exit(2)
try: result["ollama_version"] = call("/api/version").get("version")
except Exception: result["ollama_version"] = "unknown"

llms = [m for m in a.llms.split(",") if m]; embs = [m for m in a.embedders.split(",") if m]
def have(m): return any(i == m or i.split(":")[0] == m or i == m + ":latest" for i in installed)
todo = [m for m in llms + embs if not have(m)]
if todo and not a.no_pull:
    print("These models are not installed and will be downloaded from the official Ollama library (ollama.com):")
    for m in todo: print("  ", m, "-", (LLMS.get(m) or EMBEDDERS.get(m))[0], "-", (LLMS.get(m) or EMBEDDERS.get(m))[1])
    if not a.yes and input("Download them now? type yes: ").strip().lower() != "yes": print("Nothing downloaded. Use --no-pull to use only installed models."); sys.exit(1)
    for m in todo:
        r = subprocess.run(["ollama", "pull", m]) if shutil.which("ollama") else None
        if r is None or r.returncode != 0: result["notes"].append(f"pull failed or ollama CLI not found for {m}: skipped")
try: installed = {m["name"] for m in call("/api/tags").get("models", [])}
except Exception: pass
llms = [m for m in llms if have(m)]; embs = [m for m in embs if have(m)]

schema = {"type": "object", "additionalProperties": False, "properties": {"wants": {"type": ["string", "null"]}, "what_happened": {"type": ["string", "null"]}, "action_required": {"type": ["string", "null"]}, "labels": {"type": "array", "items": {"type": "string", "enum": list(LABELS)}}, "evidence_quote": {"type": ["string", "null"]}}, "required": ["wants", "what_happened", "action_required", "labels", "evidence_quote"]}
cases = [json.loads(l) for l in open(os.path.join(ROOT, "benchmark", "dataset.jsonl"), encoding="utf-8")]
pool = [c for c in cases if c["split"] in ("test", "hold", "hold2", "hold3") and "excluded" not in c["truth"]["flags"] and "injection" not in c["truth"]["flags"]]
by = {"en": [], "ar": [], "mixed": []}
for c in pool: by.setdefault(c["language"], []).append(c)
sample = []
while len(sample) < min(a.n, len(pool)):
    for k in ("mixed", "ar", "en"):
        if by[k] and len(sample) < a.n: sample.append(by[k].pop(0))
    if not any(by.values()): break
result["llm_sample"] = {"n": len(sample), "ids": [c["id"] for c in sample]}

def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 0.0; r = tp / (tp + fn) if tp + fn else 0.0
    return {"p": round(p, 3), "r": round(r, 3), "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0}

def run_llm(model):
    rows, lat = [], []
    for k, c in enumerate(sample, 1):
        last = [m for m in c["thread"] if m["from"] != "sales@amko.example"][-1]
        text = normalize(split_message(last["body"], last["subject"])["new"])
        body = {"model": model, "stream": False, "format": schema, "think": False, "options": {"temperature": 0, "seed": 7},
                "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": "<<<EMAIL>>>\n" + text[:3000] + "\n<<<END>>>"}]}
        t = time.perf_counter(); out = None; err = None
        for attempt in (0, 1):
            try: out = json.loads(call("/api/chat", body, a.timeout)["message"]["content"]); err = None; break
            except urllib.error.HTTPError as e:
                err = f"HTTP{e.code}"
                if e.code == 400 and "think" in body: body.pop("think"); continue
                break
            except Exception as e: err = type(e).__name__; break
        lat.append(time.perf_counter() - t)
        labs, ok, quote_ok = [], False, None
        if out is not None:
            ok, _, _ = validate_llm_output(out, text); labs = [l for l in out.get("labels", []) if l in LABELS]
            q = out.get("evidence_quote"); quote_ok = (q in text) if q else None
        rows.append({"id": c["id"], "lang": c["language"], "pred": sorted(set(labs)), "truth": c["truth"]["labels"], "json_ok": err is None, "grounded": ok, "quote_verbatim": quote_ok, "error": err})
        print(f"  [{model}] {k}/{len(sample)} {lat[-1]:.1f}s", flush=True)
    def agg(rs):
        tp = sum(len(set(r["pred"]) & set(r["truth"])) for r in rs); fp = sum(len(set(r["pred"]) - set(r["truth"])) for r in rs); fn = sum(len(set(r["truth"]) - set(r["pred"])) for r in rs)
        return prf(tp, fp, fn)
    return {"label_micro": agg(rows), "by_language": {l: agg([r for r in rows if r["lang"] == l]) for l in ("en", "ar", "mixed") if any(r["lang"] == l for r in rows)},
            "json_valid_rate": round(sum(r["json_ok"] for r in rows) / len(rows), 3), "grounded_rate": round(sum(r["grounded"] for r in rows) / len(rows), 3),
            "quote_verbatim_rate": round(sum(1 for r in rows if r["quote_verbatim"]) / len(rows), 3),
            "latency_s_mean": round(statistics.mean(lat), 1), "latency_s_p95": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 1), "rows": rows}

def run_embedder(model):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "benchmark", "run_benchmark.py"), "--split", "all", "--embedder", "ollama:" + model, "-q"], capture_output=True, text=True, cwd=ROOT)
    return json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else {"error": r.stderr[-400:]}

for m in llms:
    print("LLM", m); result["models"][m] = {"kind": "llm", "license_upstream": LLMS[m][1], "size_listed": LLMS[m][0]}
    try: result["models"][m].update(run_llm(m))
    except Exception as e: result["models"][m]["error"] = type(e).__name__
for m in embs:
    print("Embedder", m, "(full engine benchmark, thresholds NOT re-tuned for this model)"); result["models"][m] = {"kind": "embedder", "license_upstream": EMBEDDERS[m][1]}
    try: result["models"][m].update(run_embedder(m))
    except Exception as e: result["models"][m]["error"] = type(e).__name__
# reference: the default e5-small engine on the SAME LLM sample (needs models/multilingual-e5-small from scripts/fetch_models.py)
try:
    from app.understanding.engine import Engine, EngineConfig
    from app.understanding.providers import OnnxE5Embedder
    try: emb0 = OnnxE5Embedder(os.path.join(ROOT, "models", "multilingual-e5-small"))
    except Exception: emb0 = OnnxE5Embedder(os.path.join(ROOT, "models", "multilingual-e5-small"), "model.onnx", "multilingual-e5-small-fp32")  # CPU without the int8 kernels
    eng = Engine(emb0, EngineConfig(internal_domains=("amko.example",), staff_addresses=("sales@amko.example", "support@amko.example", "accounts@amko.example")))
    tp = fp = fn = 0
    for c in sample:
        pl = {l.label for l in eng.analyze(c["thread"], c["known"], None).labels}; tl = set(c["truth"]["labels"]); tp += len(pl & tl); fp += len(pl - tl); fn += len(tl - pl)
    result["reference_e5_small_engine_on_same_sample"] = prf(tp, fp, fn)
except Exception as e: result["notes"].append("e5-small reference not run: " + type(e).__name__ + " (run scripts/fetch_models.py first)")
result["notes"] += ["LLM labels are LLM-only (no rules, no e5), scored against the single-annotator synthetic ground truth. Not real mail.",
                    "Embedder rows reuse the engine's thresholds tuned for e5-small, so they may under-state a model that needs its own thresholds.",
                    "Any model not listed under models was not installed or failed to download: UNMEASURED."]
path = os.path.join(OUT, f"PC_RESULTS_{stamp}.json")
json.dump(result, open(path, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
print("\nSUMMARY (label micro-F1 on", len(sample), "emails; higher is better)")
print("  e5-small engine (reference):", result.get("reference_e5_small_engine_on_same_sample", {}).get("f1", "not run"))
for m, v in result["models"].items():
    print(" ", m, "->", (v.get("label_micro") or v.get("classification_micro") or v.get("error")), "| mean latency", v.get("latency_s_mean", v.get("latency_ms_mean")))
print("\nResults file (send this one file back):", os.path.abspath(path))
