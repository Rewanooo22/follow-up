"""Run the engine on dataset.jsonl and score it against the hand-written ground truth.
usage: python benchmark/run_benchmark.py --embedder {lexical|e5s-int8|e5s-fp32|DIR:ONNXNAME} [--rules 0|1] [--split dev|test|all] [--out file]
Every number it prints was measured by this script on the machine it runs on."""
import argparse, json, os, re, sys, time, resource
from collections import defaultdict
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.understanding.engine import Engine, EngineConfig
from app.understanding.providers import LexicalEmbedder, OnnxE5Embedder
from app.understanding.schema import Understanding
from app.understanding.text import normalize

ap = argparse.ArgumentParser()
ap.add_argument("--embedder", default="e5s-int8"); ap.add_argument("--rules", type=int, default=1)
ap.add_argument("--split", default="test"); ap.add_argument("--out"); ap.add_argument("--z", type=float); ap.add_argument("--rep", type=float)
ap.add_argument("--boost", type=float); ap.add_argument("--models", default=os.path.expanduser("~/models"))
ap.add_argument("-q", action="store_true"); a = ap.parse_args()
if a.embedder == "lexical": emb = LexicalEmbedder()
elif a.embedder == "e5s-int8": emb = OnnxE5Embedder(f"{a.models}/e5s", "model_qint8_avx512_vnni.onnx", "multilingual-e5-small-int8")
elif a.embedder == "e5s-fp32": emb = OnnxE5Embedder(f"{a.models}/e5s", "model.onnx", "multilingual-e5-small-fp32")
elif a.embedder.startswith("ollama:"):
    from app.understanding.providers import OllamaEmbedder
    emb = OllamaEmbedder(a.embedder.split(":", 1)[1], os.environ.get("FU_OLLAMA_HOST", "127.0.0.1:11434"))
else:
    d, n = a.embedder.split(":"); emb = OnnxE5Embedder(d, n, os.path.basename(d) + "-" + n)
cfg = EngineConfig(internal_domains=("amko.example",), staff_addresses=("sales@amko.example", "support@amko.example", "accounts@amko.example"), use_rules=bool(a.rules))
if a.z is not None: cfg.label_threshold_z = a.z
if a.rep is not None: cfg.repeat_similarity = a.rep
if a.boost is not None: cfg.cue_boost = a.boost
eng = Engine(emb, cfg)
cases = [json.loads(l) for l in open(os.path.join(os.path.dirname(__file__), "dataset.jsonl"))]
if a.split != "all": cases = [c for c in cases if c["split"] == a.split]
eng._prototypes()  # one-off prototype encoding, reported separately from per-email latency

def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 0.0; r = tp / (tp + fn) if tp + fn else 0.0
    return {"p": round(p, 3), "r": round(r, 3), "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0, "tp": tp, "fp": fp, "fn": fn}

lab = defaultdict(lambda: [0, 0, 0]); lab_lang = defaultdict(lambda: [0, 0, 0]); exact = 0
dl = [0, 0, 0]; invented = 0; no_dl_cases = 0; amb_ok = amb_n = 0
ent = defaultdict(lambda: [0, 0, 0]); flags = defaultdict(lambda: [0, 0, 0])
link_ok = 0; link_n = 0; false_link = 0
urg = [0, 0, 0]; sent_ok = 0; n = 0; lat = []; valid = 0; ungrounded = ev_total = 0; ent_halluc = ent_total = 0; leaks = 0
fails = []
SENS = ["4111 1111 1111 1111", "4111111111111111", "4242 4242 4242 4242", "29901011234567", "1234567890123"]
for c in cases:
    n += 1; t = time.perf_counter()
    u = eng.analyze(c["thread"], c["known"], None)
    lat.append((time.perf_counter() - t) * 1000)
    try: Understanding.model_validate_json(u.model_dump_json()); valid += 1
    except Exception: pass
    tr = c["truth"]; blob = u.model_dump_json()
    if any(s in blob for s in SENS): leaks += 1
    pl = {l.label for l in u.labels}; tl = set(tr["labels"])
    if "excluded" in tr["flags"]: tl = pl = set()
    exact += pl == tl
    for l in pl | tl:
        k = lab[l]; kl = lab_lang[c["language"]]
        if l in pl and l in tl: k[0] += 1; kl[0] += 1
        elif l in pl: k[1] += 1; kl[1] += 1
        else: k[2] += 1; kl[2] += 1
    # deadlines: candidates that carry a deadline-like requirement, from the latest customer message and not quoted/forwarded
    pred = {(d.resolved_date, d.resolved_time) for d in u.deadlines if d.is_deadline_cue and d.resolved_date}
    exp = {(x[0], x[1]) for x in tr["deadlines"]}
    dl[0] += len(pred & exp); dl[1] += len(pred - exp); dl[2] += len(exp - pred)
    if not exp:
        no_dl_cases += 1; invented += bool(pred)
    for x in tr["deadlines"]:
        if x[2]:
            amb_n += 1
            amb_ok += any(d.resolved_date == x[0] and d.ambiguity for d in u.deadlines)
    # entities
    srcs = " ".join(normalize(m["body"]) + " " + normalize(m["subject"]) for m in c["thread"])
    norm = lambda s: re.sub(r"[^\w]", "", s.lower())
    for kind in ("reference", "person", "organization"):
        pe = [norm(e.value) for e in u.entities if e.kind == kind]; te = [norm(v) for k, v in tr["entities"] if k == kind]
        tp = sum(any(x in p or p in x for p in pe) for x in te); fn = len(te) - tp
        fp = sum(not any(x in p or p in x for x in te) for p in pe)
        ent[kind][0] += tp; ent[kind][1] += fp; ent[kind][2] += fn
    for e in u.entities:
        ent_total += 1; ent_halluc += norm(e.value) not in norm(srcs)
    # flags
    fk = {f.kind for f in u.findings}
    pf = {"unanswered": "unanswered_request" in fk, "repeated": "repeated_question" in fk, "contradiction": "contradiction" in fk,
          "injection": "prompt_injection_suspected" in fk, "excluded": u.excluded, "supplied": "missing_info_supplied" in fk,
          "duplicate": "possible_duplicate" in fk}
    for k, v in pf.items():
        t_ = k in tr["flags"]
        if v and t_: flags[k][0] += 1
        elif v: flags[k][1] += 1
        elif t_: flags[k][2] += 1
    # links
    best = next((l.case_ref for l in u.case_links if l.strength in ("strong", "probable")), None)
    link_n += 1; link_ok += best == tr["link"]; false_link += bool(best and best != tr["link"])
    # urgency / sentiment
    pu = u.urgency == "high"; tu = tr["urgency"] == "high"
    urg[0] += pu and tu; urg[1] += pu and not tu; urg[2] += tu and not pu
    sent_ok += (u.sentiment == tr["sentiment"]) if not u.excluded else 1
    # grounding of evidence
    msgs_norm = [normalize(m["body"]) for m in c["thread"]]
    allev = [l.evidence for l in u.labels if l.evidence] + [d.evidence for d in u.deadlines] + [e.evidence for e in u.entities] + [e for f in u.findings for e in f.evidence]
    for e in allev:
        ev_total += 1
        body = msgs_norm[e.message_index] if e.message_index < len(msgs_norm) else ""
        body_all = " ".join(msgs_norm)
        # evidence is read from the MASKED text, so compare after removing masked spans' effect
        ungrounded += not (e.text in body or e.text in body_all or "[MASKED" in e.text)
    if pl != tl or pred != exp or ((pf["unanswered"]) != ("unanswered" in tr["flags"])) or (best != tr["link"]):
        fails.append({"id": c["id"], "labels": [sorted(pl), sorted(tl)], "deadlines": [sorted(map(str, pred)), sorted(map(str, exp))],
                      "unanswered": [pf["unanswered"], "unanswered" in tr["flags"]], "link": [best, tr["link"]]})
micro = prf(sum(v[0] for v in lab.values()), sum(v[1] for v in lab.values()), sum(v[2] for v in lab.values()))
res = {"embedder": emb.name, "rules": bool(a.rules), "split": a.split, "n_emails": n, "classification_micro": micro,
       "classification_exact_set_match": round(exact / n, 3),
       "classification_by_language_micro": {k: prf(*v) for k, v in lab_lang.items()},
       "per_label": {k: prf(*v) for k, v in sorted(lab.items())},
       "deadline_exact_match": prf(*dl), "invented_deadline_rate_on_no_deadline_emails": round(invented / max(1, no_dl_cases), 3),
       "ambiguity_flagged_when_expected": f"{amb_ok}/{amb_n}", "entities": {k: prf(*v) for k, v in ent.items()},
       "entity_values_not_in_source_rate": round(ent_halluc / max(1, ent_total), 3),
       "flags": {k: prf(*v) for k, v in flags.items()}, "case_link_accuracy": round(link_ok / link_n, 3), "false_links": false_link,
       "urgency_high": prf(*urg), "sentiment_accuracy": round(sent_ok / n, 3),
       "evidence_ungrounded_rate": round(ungrounded / max(1, ev_total), 4), "evidence_items": ev_total,
       "schema_valid_rate": round(valid / n, 3), "sensitive_value_leaks_in_output": leaks,
       "latency_ms_mean": round(sum(lat) / n, 1), "latency_ms_p95": round(sorted(lat)[int(0.95 * (n - 1))], 1),
       "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024, "failures": fails}
out = json.dumps(res, indent=1, ensure_ascii=False)
if a.out: open(a.out, "w").write(out)
print(out if "-q" not in sys.argv else json.dumps({k: v for k, v in res.items() if k != "failures"}))
