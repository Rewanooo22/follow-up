"""Email intake (spec 5.1). Order: parse, route employee mail, filter point B (exclusion, masking), dedupe, match, assign.

Nothing in here talks to a network. AI analysis is DEFERRED (spec 6.2): every case is analysed by humans.
"""
import hashlib
import json
import re
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.utils import getaddresses, parsedate_to_datetime

from . import config
from .cases import create_case, link_email
from .db import audit, case_event, init_db, iso, tx, utcnow
from .filters import apply_filter

REF_PATTERN = re.compile(r"\[REF:([A-Z2-7]{16})\]")
CASE_PATTERN = re.compile(r"\bC-\d{6}\b")


def norm_subject(s: str) -> str:
    s = (s or "").strip()
    while True:
        n = re.sub(r"(?i)^\s*(re|fw|fwd|aw)\s*:\s*", "", s)
        if n == s:
            break
        s = n
    return re.sub(r"\s+", " ", s).strip().lower()


def _addrs(msg, *names) -> list[str]:
    vals = []
    for n in names:
        vals += msg.get_all(n, [])
    return sorted({a.lower() for _, a in getaddresses(vals) if a})


def body_text(msg) -> str:
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        return part.get_content()
    part = msg.get_body(preferencelist=("html",))
    if part is not None:
        h = part.get_content()
        h = re.sub(r"(?is)<(script|style).*?</\1>", "", h)
        h = re.sub(r"(?s)<[^>]+>", " ", h)
        return re.sub(r"[ \t]+", " ", h)
    return ""


def parse(raw: bytes):
    msg = message_from_bytes(raw, policy=policy.default)
    mid = (msg.get("Message-ID") or "").strip().strip("<>").lower()
    from_addrs = _addrs(msg, "From")
    try:
        sent = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc) if msg.get("Date") else None
    except Exception:
        sent = None
    return {
        "msg": msg,
        "message_id": mid,
        # exactly one From address or none at all: with several, no single sender can be trusted (ingest() rejects it)
        "from_addr": from_addrs[0] if len(from_addrs) == 1 else "",
        "from_count": len(from_addrs),
        "to": _addrs(msg, "To", "X-Original-To", "Delivered-To"),
        "cc": _addrs(msg, "Cc"),
        "subject": str(msg.get("Subject") or ""),
        "body": body_text(msg),
        "sent": sent,
        "in_reply_to": (msg.get("In-Reply-To") or "").strip().strip("<>").lower(),
        "references": [r.strip("<>").lower() for r in (msg.get("References") or "").split() if r.strip()],
    }


def _hash(p) -> str:
    h = hashlib.sha256()
    for part in (p["from_addr"], norm_subject(p["subject"]), p["body"].strip()):
        h.update(part.encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.hexdigest()


def ingest(con, provider_id: str, raw: bytes, received_utc: datetime | None = None, reply_handler=None) -> dict:
    """Process one delivery copy. Idempotent on provider_id. Returns a small result dict."""
    init_db(con)
    received_utc = received_utc or utcnow()
    p = parse(raw)
    now = utcnow()

    if con.execute("SELECT 1 FROM deliveries WHERE provider_id=?", (provider_id,)).fetchone() or \
       con.execute("SELECT 1 FROM excluded_metadata WHERE provider_id=?", (provider_id,)).fetchone() or \
       con.execute("SELECT 1 FROM replies WHERE message_id=?", (f"{p['message_id'] or provider_id}",)).fetchone():
        return {"result": "already_processed"}

    # 0. A message must name exactly one sender. With none or several (e.g. "From: outsider, employee") nothing
    #    downstream can say who sent it, so it is not stored: metadata only, like an excluded email.
    if p["from_count"] != 1:
        with tx(con):
            con.execute("INSERT INTO excluded_metadata(message_id,provider_id,category,received_utc,created_utc) VALUES (?,?,?,?,?)",
                        (p["message_id"] or provider_id, provider_id, "invalid_sender", iso(received_utc), iso(now)))
            audit(con, "system", "email_excluded", provider_id, f"category=invalid_sender from_count={p['from_count']}", now)
        return {"result": "excluded", "category": "invalid_sender"}

    # 1. Mail from an employee directory address is NOT a customer email.
    emp = con.execute("SELECT id FROM employees WHERE lower(email)=? AND active=1", (p["from_addr"],)).fetchone()
    # A message that answers one of our reminders is a REPLY CANDIDATE whatever the sender is: an unknown
    # sender must be recorded as a rejected reply (R14), never turned into a new customer case.
    is_reply_candidate = bool(REF_PATTERN.search(p["subject"]) or REF_PATTERN.search(p["body"])) or \
        con.execute("SELECT 1 FROM outbox WHERE message_id=?", (p["in_reply_to"],)).fetchone() is not None
    if emp is not None or is_reply_candidate:
        if reply_handler is None:
            from .replies import handle_reply as reply_handler
        # The reply's timer restarts at the moment the message was RECEIVED, not when this job happened to run.
        return reply_handler(con, p, raw, received_utc, provider_id, now=received_utc)

    # 2. Filter point B before anything is stored (R16, C19). Order is the D31 default (UNRESOLVED).
    fr = apply_filter(p["from_addr"], p["subject"], p["body"], config.UNRESOLVED.EXCLUSION_BEFORE_MASKING)
    if fr.excluded:
        with tx(con):
            con.execute("INSERT INTO excluded_metadata(message_id,provider_id,category,received_utc,created_utc) VALUES (?,?,?,?,?)",
                        (p["message_id"] or provider_id, provider_id, fr.category, iso(received_utc), iso(now)))
            audit(con, "system", "email_excluded", provider_id, f"category={fr.category}", now)
        return {"result": "excluded", "category": fr.category}

    chash = _hash({"from_addr": p["from_addr"], "subject": fr.subject, "body": fr.body})
    logical_id = p["message_id"] or f"nomid:{chash}"
    result = {}
    with tx(con):
        row = con.execute("SELECT id FROM emails WHERE message_id=?", (logical_id,)).fetchone()
        # same content from a different Message-ID is NOT merged automatically (stated limit); only exact id match dedupes
        if row is None:
            cur = con.execute(
                "INSERT INTO emails(message_id,content_hash,from_addr,subject,body,body_masked_count,sent_utc,received_utc,created_utc) VALUES (?,?,?,?,?,?,?,?,?)",
                (logical_id, chash, p["from_addr"], fr.subject, fr.body, sum(fr.counts.values()),
                 iso(p["sent"]) if p["sent"] else None, iso(received_utc), iso(now)))
            email_id = cur.lastrowid
            is_new_email = True
        else:
            email_id = row["id"]
            is_new_email = False
        source_mailbox = next((a for a in p["to"] + p["cc"] if con.execute("SELECT 1 FROM source_mailboxes WHERE address=?", (a,)).fetchone()), None)
        con.execute("INSERT INTO deliveries(email_id,provider_id,source_mailbox,to_json,cc_json,received_utc) VALUES (?,?,?,?,?,?)",
                    (email_id, provider_id, source_mailbox, json.dumps(p["to"]), json.dumps(p["cc"]), iso(received_utc)))
        if not is_new_email:
            result = {"result": "duplicate_delivery_copy", "email_id": email_id}
        else:
            result = _route_new_email(con, p, email_id, fr, now)
    return result


def _find_thread_case(con, p) -> int | None:
    ids = [i for i in ([p["in_reply_to"]] + p["references"]) if i]
    for i in ids:
        r = con.execute("SELECT ce.case_id FROM emails e JOIN case_emails ce ON ce.email_id=e.id WHERE e.message_id=?", (i,)).fetchone()
        if r:
            return r["case_id"]
    # A Case ID in the subject links the email only when its sender already wrote on that case. Case IDs are
    # sequential and easy to guess, so anyone else who names one gets a new case plus a review item (see below).
    r = _mentioned_case(con, p)
    if r and _sender_on_case(con, r["id"], p["from_addr"]):
        return r["id"]
    return None


def _mentioned_case(con, p):
    m = CASE_PATTERN.search(p["subject"] or "")
    return con.execute("SELECT id, case_code FROM cases WHERE case_code=?", (m.group(0),)).fetchone() if m else None


def _sender_on_case(con, case_id: int, from_addr: str) -> bool:
    return con.execute("SELECT 1 FROM case_emails ce JOIN emails e ON e.id=ce.email_id WHERE ce.case_id=? AND lower(e.from_addr)=?",
                       (case_id, (from_addr or "").lower())).fetchone() is not None


def _review(con, kind, case_id, email_id, detail, now):
    con.execute("INSERT INTO review_items(kind,case_id,email_id,detail,created_utc) VALUES (?,?,?,?,?)",
                (kind, case_id, email_id, detail, iso(now)))


def _route_new_email(con, p, email_id, fr, now) -> dict:
    subject = fr.subject
    case_id = _find_thread_case(con, p)
    if case_id is not None:
        st = con.execute("SELECT status FROM cases WHERE id=?", (case_id,)).fetchone()["status"]
        if st == "RESOLVED":
            # D7 default A (UNRESOLVED): the email waits in the review queue for the Admin (C13 is the confirmed authority).
            _review(con, "customer_email_after_resolution", case_id, email_id,
                    "Customer email arrived on a RESOLVED case. Admin decides whether to reopen the same Case ID (C13).", now)
            case_event(con, case_id, "email_held_for_admin", "system", f"email_id={email_id}", now)
            return {"result": "held_after_resolution", "case_id": case_id, "email_id": email_id}
        link_email(con, case_id, email_id, now=now)
        return {"result": "linked_to_case", "case_id": case_id, "email_id": email_id}

    case_id = create_case(con, subject, email_id, now)
    # uncertain match: same sender and same normalised subject on an open case, no thread evidence. Never auto-merge (R8).
    cand = con.execute(
        "SELECT c.id, c.case_code FROM cases c JOIN case_emails ce ON ce.case_id=c.id JOIN emails e ON e.id=ce.email_id "
        "WHERE c.id!=? AND c.status!='RESOLVED' AND e.from_addr=? AND lower(trim(e.subject))=?",
        (case_id, p["from_addr"], norm_subject(subject))).fetchall()
    for c in cand:
        _review(con, "possible_related_case", case_id, email_id, f"Possibly related to {c['case_code']} (same sender and subject, no thread evidence). Not merged.", now)
    named = _mentioned_case(con, p)
    if named is not None and named["id"] != case_id:
        _review(con, "possible_related_case", case_id, email_id,
                f"The subject names {named['case_code']}, but this sender has not written on that case before. Not linked automatically. Check whether it belongs there.", now)
    # assignment (C2, C3): manual by default.
    assigned = None
    if config.UNRESOLVED.ASSIGN_BY_MAILBOX_AUTO:  # UNRESOLVED (P7). Off by default.
        boxes = [r["source_mailbox"] for r in con.execute("SELECT source_mailbox FROM deliveries WHERE email_id=?", (email_id,))]
        emps = {con.execute("SELECT employee_id FROM source_mailboxes WHERE address=?", (b,)).fetchone()["employee_id"] for b in boxes if b}
        if len(emps) == 1:
            from .cases import assign
            assigned = emps.pop()
            assign(con, case_id, assigned, "system:mailbox-rule", now)
        else:
            _review(con, "manual_assignment_needed", case_id, email_id, "Responsible employee could not be established reliably. Not guessed (R7).", now)
    else:
        _review(con, "manual_assignment_needed", case_id, email_id, "Manual assignment is the default (C2, C3).", now)
    # deadlines are never created here: extraction is deferred (V4 gate missing, AI deferred).
    return {"result": "case_created", "case_id": case_id, "email_id": email_id, "assigned": assigned}


def run_source(con, source, reply_handler=None) -> dict:
    """Sync one source with sync_state bookkeeping and stale-sync visibility (R18)."""
    init_db(con)
    stats = {"ok": 0, "errors": 0}
    started = utcnow()
    con.execute("INSERT INTO job_runs(job,started_utc) VALUES (?,?)", (f"sync:{source.name}", iso(started)))
    job_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
    try:
        for m in source.fetch():
            try:
                r = ingest(con, m.provider_id, m.raw, m.received_utc, reply_handler)
                stats[r["result"]] = stats.get(r["result"], 0) + 1
                stats["ok"] += 1
                if hasattr(source, "mark_done"):   # a polling source skips it next time; a failed one is retried
                    source.mark_done(con, m.provider_id)
            except Exception as e:  # one bad message must not stop the batch; it is recorded
                stats["errors"] += 1
                # error CLASS only: with real mail an exception message can quote message content (e.g. decode errors)
                audit(con, "system", "ingest_error", m.provider_id, type(e).__name__)
        con.execute("INSERT INTO sync_state(source,last_ok_utc,items_total) VALUES (?,?,?) ON CONFLICT(source) DO UPDATE SET last_ok_utc=excluded.last_ok_utc, items_total=items_total+?",
                    (source.name, iso(utcnow()), stats["ok"], stats["ok"]))
        con.execute("UPDATE job_runs SET finished_utc=?, ok=1, detail=? WHERE id=?", (iso(utcnow()), json.dumps(stats), job_id))
    except Exception as e:
        con.execute("INSERT INTO sync_state(source,last_error,last_error_utc) VALUES (?,?,?) ON CONFLICT(source) DO UPDATE SET last_error=excluded.last_error, last_error_utc=excluded.last_error_utc",
                    (source.name, f"{type(e).__name__}: {e}", iso(utcnow())))
        con.execute("UPDATE job_runs SET finished_utc=?, ok=0, detail=? WHERE id=?", (iso(utcnow()), str(e), job_id))
        raise
    return stats
