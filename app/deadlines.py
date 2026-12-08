"""Deadline records and Admin review (R12, R13, C7, C8).

VALIDATION IS INCOMPLETE: the Version 4 10-check gate was not provided (DEFERRED). No check list is invented.
These functions only store versions and record the Admin's decision. A 'confirmed' status here means
'the Admin confirmed it'. It does NOT mean it passed the missing V4 validation gate.
Nothing extracts deadlines automatically: AI is deferred, so deadlines are entered by a human (source_kind 'manual')
and always start as pending_review.
"""
from datetime import date, datetime, timezone

from . import schedule
from .cases import RuleError
from .db import audit, case_event, iso, tx, utcnow

V4_NOTICE = "Deadline validation is INCOMPLETE: the Version 4 deadline gate has not been supplied (DEFERRED). Admin confirmation is not V4 validation."


def propose(con, case_id: int, quote: str, source_email_id: int | None, when: datetime | date, actor: str,
            justification: str | None = None, now: datetime | None = None) -> int:
    """Create a deadline with version 1 in pending_review. A date-only value gets 09:00 (C8)."""
    now = now or utcnow()
    if not (quote or "").strip():
        raise RuleError("the original customer quote is required (R12)")
    date_only = isinstance(when, date) and not isinstance(when, datetime)
    when_utc = schedule.default_deadline_time(when) if date_only else when.astimezone(timezone.utc)
    with tx(con):
        if con.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone() is None:
            raise RuleError("case not found")
        did = con.execute("INSERT INTO deadlines(case_id,created_utc) VALUES (?,?)", (case_id, iso(now))).lastrowid
        con.execute("INSERT INTO deadline_versions(deadline_id,version,original_quote,source_email_id,interpreted_utc,date_only,validation_status,justification,approver,created_utc,source_kind) "
                    "VALUES (?,?,?,?,?,?,?,?,NULL,?,'manual')",
                    (did, 1, quote.strip(), source_email_id, iso(when_utc), int(date_only), "pending_review", justification, iso(now)))
        case_event(con, case_id, "deadline_proposed", actor, f"deadline_id={did}", now)
        audit(con, actor, "deadline_proposed", str(did), None, now)
    return did


def _latest(con, deadline_id):
    return con.execute("SELECT * FROM deadline_versions WHERE deadline_id=? ORDER BY version DESC LIMIT 1", (deadline_id,)).fetchone()


def decide(con, deadline_id: int, action: str, actor: str, role: str, justification: str | None = None,
           new_when: datetime | date | None = None, now: datetime | None = None) -> int:
    """Admin only (C7). Every decision is a NEW append-only version carrying both sources and the approver (R13).
    actions: confirm, reject, correct (needs new_when), set_manually (needs new_when AND a justification)."""
    now = now or utcnow()
    if role != "Admin":
        raise RuleError("only the Admin may review deadlines (C7)")
    if action not in ("confirm", "reject", "correct", "set_manually"):
        raise RuleError("unknown action")
    if action in ("correct", "set_manually") and new_when is None:
        raise RuleError("a new date/time is required")
    if action in ("reject", "set_manually") and not (justification or "").strip():
        raise RuleError("a justification is required")
    with tx(con):
        cur = _latest(con, deadline_id)
        if cur is None:
            raise RuleError("deadline not found")
        when_iso, date_only = cur["interpreted_utc"], cur["date_only"]
        if new_when is not None:
            d_only = isinstance(new_when, date) and not isinstance(new_when, datetime)
            when_iso = iso(schedule.default_deadline_time(new_when) if d_only else new_when.astimezone(timezone.utc))
            date_only = int(d_only)
        status = {"confirm": "confirmed", "reject": "rejected", "correct": "confirmed", "set_manually": "confirmed"}[action]
        v = cur["version"] + 1
        con.execute("INSERT INTO deadline_versions(deadline_id,version,original_quote,source_email_id,interpreted_utc,date_only,validation_status,justification,approver,created_utc,source_kind) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (deadline_id, v, cur["original_quote"], cur["source_email_id"], when_iso, date_only, status, justification, actor, iso(now), action))
        case_id = con.execute("SELECT case_id FROM deadlines WHERE id=?", (deadline_id,)).fetchone()["case_id"]
        case_event(con, case_id, f"deadline_{action}", actor, f"deadline_id={deadline_id} v{v}", now)
        audit(con, actor, f"deadline_{action}", str(deadline_id), f"v{v}", now)
    return v


def current(con, case_id: int):
    rows = con.execute("SELECT d.id deadline_id, v.* FROM deadlines d JOIN deadline_versions v ON v.deadline_id=d.id "
                       "WHERE d.case_id=? AND v.version=(SELECT MAX(version) FROM deadline_versions WHERE deadline_id=d.id) ORDER BY d.id", (case_id,)).fetchall()
    return rows
