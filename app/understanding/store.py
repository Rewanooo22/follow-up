"""Persistence glue. Deterministic application code: it calls the engine, validates, and inserts one row.
The engine itself has no connection. This module never updates cases, deadlines, assignments or the outbox."""
from __future__ import annotations
import json
import os
import time
from datetime import datetime
from ..db import audit, iso, utcnow
from .engine import Engine, EngineConfig, PROCESSING_VERSION
from .schema import Understanding

_ENGINE: Engine | None = None


def ai_enabled() -> bool:
    return os.environ.get("FU_AI_ENABLED", "0") == "1"


def build_engine() -> Engine:
    """Embedder: pinned local ONNX model if present, else the model-free lexical baseline (labelled in the output)."""
    global _ENGINE
    if _ENGINE is None:
        from .providers import LexicalEmbedder, OnnxE5Embedder
        mdir = os.environ.get("FU_AI_MODEL_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "models", "multilingual-e5-small"))
        try:
            emb = OnnxE5Embedder(mdir, os.environ.get("FU_AI_ONNX", "model_qint8_avx512_vnni.onnx"), "multilingual-e5-small")
        except Exception:  # noqa: BLE001 - missing model/runtime: degrade, never fail the app
            emb = LexicalEmbedder()
        from .. import config
        cfg = EngineConfig(internal_domains=tuple(d for d in [config.UNRESOLVED.COMPANY_DOMAIN] if d))
        _ENGINE = Engine(emb, cfg)
    return _ENGINE


def reset_engine():
    global _ENGINE
    _ENGINE = None


def health() -> dict:
    h = {"enabled": ai_enabled(), "processing_version": PROCESSING_VERSION, "external_calls": False}
    if ai_enabled():
        try:
            e = build_engine()
            t = time.perf_counter()
            e.analyze([{"from": "x@y.example", "subject": "health", "body": "Please confirm the status of order PO-1."}])
            h.update(ok=True, model=e.model_name, probe_ms=int((time.perf_counter() - t) * 1000))
        except Exception as ex:  # noqa: BLE001
            h.update(ok=False, error=type(ex).__name__)
    return h


def _thread_for_case(con, case_id: int) -> list[dict]:
    rows = con.execute("SELECT em.* FROM case_emails ce JOIN emails em ON em.id=ce.email_id WHERE ce.case_id=? ORDER BY em.received_utc", (case_id,)).fetchall()
    thread = [{"from": r["from_addr"], "subject": r["subject"] or "", "body": "" if r["content_purged"] else (r["body"] or ""),
               "sent": r["sent_utc"] or r["received_utc"], "message_id": r["message_id"]} for r in rows]
    # Accepted employee replies (replies table keeps no body): added as empty staff messages so "unanswered" is not
    # reported for a case that staff already answered. Rejected replies never count. Role is set by this code, not by the sender.
    for r in con.execute("SELECT from_addr, received_utc, message_id FROM replies WHERE case_id=? AND accepted=1", (case_id,)).fetchall():
        thread.append({"from": r["from_addr"], "subject": "", "body": "", "sent": r["received_utc"], "message_id": r["message_id"], "app_role": "staff"})
    thread.sort(key=lambda m: str(m["sent"] or ""))
    return thread


def _known_cases(con, case_id: int, limit: int = 200) -> list[dict]:
    """Other cases as link candidates. Read-only. The engine only ever returns suggestions; a person decides."""
    from ..intake import norm_subject
    from .extract import reference_tokens
    out = []
    for c in con.execute("SELECT id, case_code, subject FROM cases WHERE id<>? ORDER BY id DESC LIMIT ?", (case_id, limit)).fetchall():
        ems = con.execute("SELECT em.* FROM case_emails ce JOIN emails em ON em.id=ce.email_id WHERE ce.case_id=? ORDER BY em.received_utc", (c["id"],)).fetchall()
        if not ems:
            continue
        refs = set()
        for e in ems:
            refs |= reference_tokens((e["subject"] or "") + "\n" + ("" if e["content_purged"] else (e["body"] or "")))
        out.append({"case_ref": c["case_code"], "message_ids": [e["message_id"] for e in ems if e["message_id"]],
                    "reference_numbers": sorted(refs), "sender": (ems[0]["from_addr"] or "").lower(),
                    "norm_subject": norm_subject(ems[0]["subject"] or ""), "summary_text": (c["subject"] or ems[0]["subject"] or "")[:300]})
    return out


def analyze_case(con, case_id: int, actor: str) -> dict:
    """Run the engine for one case and store the suggestion. Returns the stored row summary."""
    if not ai_enabled():
        raise RuntimeError("AI engine is switched off (FU_AI_ENABLED=0)")
    thread = _thread_for_case(con, case_id)
    t = time.perf_counter()
    try:
        eng = build_engine()
        known = _known_cases(con, case_id)
        u = eng.analyze(thread, known)
        Understanding.model_validate_json(u.model_dump_json())  # strict re-validation before storing
        ms = int((time.perf_counter() - t) * 1000)
        status, err, js = "ok", None, u.model_dump_json()
        prov, model = u.provider, u.model
    except Exception as ex:  # noqa: BLE001 - a failure must not affect the case or the app
        ms = int((time.perf_counter() - t) * 1000)
        status, err, js, prov, model = "failed", type(ex).__name__, None, "unknown", "unknown"
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("INSERT INTO email_understanding(case_id,created_utc,created_by,provider,model,processing_version,status,duration_ms,error,result_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (case_id, iso(utcnow()), actor, prov, model, PROCESSING_VERSION, status, ms, err, js))
        audit(con, actor, "ai_analysis_" + status, str(case_id), f"{ms} ms")   # no email text in the audit trail
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {"status": status, "duration_ms": ms}


def latest_for_case(con, case_id: int) -> dict | None:
    r = con.execute("SELECT * FROM email_understanding WHERE case_id=? ORDER BY id DESC LIMIT 1", (case_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["u"] = json.loads(d["result_json"]) if d["result_json"] else None
    return d


# ---- background queue (backlog 7) ---------------------------------------------------------------------------
MAX_ATTEMPTS = 3


def _min_interval_s() -> int:
    return int(os.environ.get("FU_AI_MIN_INTERVAL_S", "60"))


def enqueue(con, case_id: int, actor: str, now: datetime | None = None) -> dict:
    """Queue one analysis. At most one pending row per case (unique index) and a per-case rate limit against the latest stored analysis."""
    from datetime import timedelta
    now = now or utcnow()
    if not ai_enabled():
        return {"queued": False, "reason": "ai_off"}
    if con.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone() is None:
        return {"queued": False, "reason": "no_such_case"}
    last = con.execute("SELECT created_utc FROM email_understanding WHERE case_id=? ORDER BY id DESC LIMIT 1", (case_id,)).fetchone()
    if last and (now - _parse(last[0])).total_seconds() < _min_interval_s():
        return {"queued": False, "reason": "rate_limited"}
    try:
        con.execute("INSERT INTO ai_queue(case_id,requested_utc,requested_by,next_attempt_utc) VALUES (?,?,?,?)", (case_id, iso(now), actor, iso(now)))
    except Exception:  # unique index: already pending
        return {"queued": False, "reason": "already_pending"}
    return {"queued": True}


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def enqueue_unanalysed(con, actor: str = "ai-worker", limit: int = 50, now: datetime | None = None) -> int:
    n = 0
    for r in con.execute("SELECT id FROM cases WHERE id NOT IN (SELECT case_id FROM email_understanding WHERE status='ok') ORDER BY id LIMIT ?", (limit,)).fetchall():
        n += bool(enqueue(con, r["id"], actor, now).get("queued"))
    return n


def process_queue(con, max_items: int = 10, now: datetime | None = None) -> dict:
    """Run due queue rows once. Failure: retry with backoff 30 s, 60 s, then 'dead' after MAX_ATTEMPTS. Never raises for one bad case."""
    from datetime import timedelta
    now = now or utcnow()
    out = {"done": 0, "retry": 0, "dead": 0}
    if not ai_enabled():
        return out | {"skipped": "ai_off"}
    rows = con.execute("SELECT * FROM ai_queue WHERE state='pending' AND next_attempt_utc<=? ORDER BY id LIMIT ?", (iso(now), max_items)).fetchall()
    for r in rows:
        try:
            res = analyze_case(con, r["case_id"], "ai-worker")
            ok, err = res["status"] == "ok", "analysis_failed"
        except Exception as ex:  # noqa: BLE001
            ok, err = False, type(ex).__name__
        att = r["attempts"] + 1
        if ok:
            con.execute("UPDATE ai_queue SET state='done', attempts=?, finished_utc=?, last_error=NULL WHERE id=?", (att, iso(now), r["id"]))
            out["done"] += 1
        elif att >= MAX_ATTEMPTS:
            con.execute("UPDATE ai_queue SET state='dead', attempts=?, finished_utc=?, last_error=? WHERE id=?", (att, iso(now), err, r["id"]))
            out["dead"] += 1
        else:
            con.execute("UPDATE ai_queue SET attempts=?, last_error=?, next_attempt_utc=? WHERE id=?", (att, err, iso(now + timedelta(seconds=30 * 2 ** (att - 1))), r["id"]))
            out["retry"] += 1
    return out
