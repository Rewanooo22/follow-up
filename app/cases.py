"""Case lifecycle. Statuses and rules: R9, R10, C2, C3, C13. All state changes are in a transaction and logged."""
from datetime import datetime

from . import config
from .db import audit, case_event, iso, parse_iso, tx, utcnow

OPEN_STATUSES = ("NOT_REPLIED", "REPLIED", "IN_PROGRESS")


class RuleError(Exception):
    pass


def new_case_code(con) -> str:
    n = con.execute("SELECT COALESCE(MAX(id),0)+1 FROM cases").fetchone()[0]
    return f"C-{n:06d}"


def create_case(con, subject: str, email_id: int, now: datetime | None = None, actor: str = "system") -> int:
    """R10/C6: the 48h timer starts at case creation, assigned or not. Call inside a transaction."""
    now = now or utcnow()
    code = new_case_code(con)
    cur = con.execute(
        "INSERT INTO cases(case_code,status,subject,created_utc,timer_start_utc) VALUES (?, 'NOT_REPLIED', ?, ?, ?)",
        (code, subject, iso(now), iso(now)),
    )
    cid = cur.lastrowid
    con.execute("INSERT INTO case_emails(case_id,email_id) VALUES (?,?)", (cid, email_id))
    case_event(con, cid, "case_created", actor, f"{code}; timer started", now)
    return cid


def link_email(con, case_id: int, email_id: int, actor="system", now=None):
    con.execute("INSERT OR IGNORE INTO case_emails(case_id,email_id) VALUES (?,?)", (case_id, email_id))
    case_event(con, case_id, "email_linked", actor, f"email_id={email_id}", now)


def assign(con, case_id: int, employee_id: int | None, actor: str, now: datetime | None = None) -> None:
    """Manual assignment (C2, C3). Reassignment revokes active REFs (R14). Call inside a transaction."""
    now = now or utcnow()
    row = con.execute("SELECT assigned_employee_id, status FROM cases WHERE id=?", (case_id,)).fetchone()
    if row is None:
        raise RuleError("case not found")
    if row["status"] == "RESOLVED":
        raise RuleError("case is RESOLVED; reopen it first (Admin)")
    if employee_id is not None:
        e = con.execute("SELECT active FROM employees WHERE id=?", (employee_id,)).fetchone()
        if e is None or not e["active"]:
            raise RuleError("employee not found or inactive")
    old = row["assigned_employee_id"]
    if old == employee_id:
        return
    con.execute("UPDATE cases SET assigned_employee_id=? WHERE id=?", (employee_id, case_id))
    revoked = con.execute("UPDATE refs SET state='revoked' WHERE case_id=? AND state='active'", (case_id,)).rowcount
    con.execute("INSERT INTO assignments(case_id,from_employee_id,to_employee_id,ts_utc,actor) VALUES (?,?,?,?,?)",
                (case_id, old, employee_id, iso(now), actor))
    case_event(con, case_id, "assigned", actor, f"from={old} to={employee_id}; refs_revoked={revoked}", now)
    audit(con, actor, "case_assigned", str(case_id), f"from={old} to={employee_id}", now)
    # an assignment resolves any open manual-assignment review item for this case
    con.execute(
        "UPDATE review_items SET status='done', resolved_utc=?, resolved_by=?, resolution='assigned' WHERE case_id=? AND kind IN ('manual_assignment_needed','reminder_due_unassigned') AND status='open'",
        (iso(now), actor, case_id),
    )


def apply_status(con, case_id: int, status: str, actor: str, now: datetime | None = None, source: str = "employee_reply") -> None:
    """R9: valid transitions only, from a validated employee reply. Restarts the timer (R10)."""
    now = now or utcnow()
    if status not in ("REPLIED", "IN_PROGRESS", "RESOLVED"):
        raise RuleError(f"status {status} cannot be applied")
    row = con.execute("SELECT status FROM cases WHERE id=?", (case_id,)).fetchone()
    if row is None:
        raise RuleError("case not found")
    if row["status"] == "RESOLVED":
        raise RuleError("case already RESOLVED")
    con.execute("UPDATE cases SET status=?, timer_start_utc=?, sim_timer_start_utc=NULL, resolved_utc=? WHERE id=?",
                (status, iso(now), iso(now) if status == "RESOLVED" else None, case_id))
    case_event(con, case_id, "status_changed", actor, f"{row['status']} -> {status} via {source}; timer restarted", now)


def restart_timer(con, case_id: int, at: datetime, actor: str, reason: str) -> None:
    con.execute("UPDATE cases SET timer_start_utc=? WHERE id=? AND status!='RESOLVED'", (iso(at), case_id))
    case_event(con, case_id, "timer_restarted", actor, reason, at)


def reopen(con, case_id: int, actor: str, role: str, now: datetime | None = None) -> None:
    """C13 CONFIRMED: the Admin decides whether to reopen the same Case ID.
    UNRESOLVED (D7/P5) defaults used here: reopened status NOT_REPLIED with a new timer."""
    now = now or utcnow()
    if role != "Admin":
        raise RuleError("only the Admin may reopen a case (C13)")
    row = con.execute("SELECT status FROM cases WHERE id=?", (case_id,)).fetchone()
    if row is None or row["status"] != "RESOLVED":
        raise RuleError("only a RESOLVED case can be reopened")
    con.execute("UPDATE cases SET status='NOT_REPLIED', resolved_utc=NULL, sim_timer_start_utc=NULL, timer_start_utc=?, reopened_count=reopened_count+1 WHERE id=?",
                (iso(now), case_id))
    con.execute("UPDATE refs SET state='revoked' WHERE case_id=? AND state='active'", (case_id,))
    case_event(con, case_id, "reopened", actor, "status NOT_REPLIED, new timer (D7/P5 default, UNRESOLVED)", now)
    audit(con, actor, "case_reopened", str(case_id), None, now)
