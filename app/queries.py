"""Read models for the dashboard and the JSON API. All SQL is parameterised; sort columns come from a whitelist."""
from datetime import datetime, timedelta

from . import config, schedule
from .db import get_setting, iso, parse_iso, utcnow

SORTS = {
    "created": "c.created_utc", "status": "c.status", "code": "c.case_code", "subject": "c.subject",
    "assignee": "e.name", "timer": "c.timer_start_utc",
}
PAGE_SIZE = 15


def overdue_clauses(now: datetime):
    """D17 (UNRESOLVED) default C: show both definitions separately."""
    no_reply_cut = iso(now - timedelta(hours=config.UNRESOLVED.OVERDUE_NO_REPLY_HOURS))
    return no_reply_cut


def overview(con, now: datetime | None = None) -> dict:
    now = now or utcnow()
    one = lambda q, *a: con.execute(q, a).fetchone()[0]
    cut = overdue_clauses(now)
    return {
        "open_cases": one("SELECT COUNT(*) FROM cases WHERE status!='RESOLVED'"),
        "unanswered": one("SELECT COUNT(*) FROM cases WHERE status='NOT_REPLIED'"),
        "in_progress": one("SELECT COUNT(*) FROM cases WHERE status='IN_PROGRESS'"),
        "replied": one("SELECT COUNT(*) FROM cases WHERE status='REPLIED'"),
        "resolved": one("SELECT COUNT(*) FROM cases WHERE status='RESOLVED'"),
        "overdue_no_reply": one("SELECT COUNT(*) FROM cases WHERE status!='RESOLVED' AND timer_start_utc<=?", cut),
        "overdue_deadline": one(
            "SELECT COUNT(DISTINCT c.id) FROM cases c JOIN deadlines d ON d.case_id=c.id JOIN deadline_versions v ON v.deadline_id=d.id "
            "WHERE c.status!='RESOLVED' AND v.validation_status='confirmed' AND v.interpreted_utc<? AND v.version=(SELECT MAX(version) FROM deadline_versions WHERE deadline_id=d.id)", iso(now)),
        "pending_reviews": one("SELECT COUNT(*) FROM review_items WHERE status='open'") + one(
            "SELECT COUNT(*) FROM deadline_versions v WHERE v.validation_status='pending_review' AND v.version=(SELECT MAX(version) FROM deadline_versions WHERE deadline_id=v.deadline_id)"),
        "unassigned": one("SELECT COUNT(*) FROM cases WHERE status!='RESOLVED' AND assigned_employee_id IS NULL"),
        "workload": [dict(r) for r in con.execute(
            "SELECT e.id, e.name, COUNT(c.id) n FROM employees e LEFT JOIN cases c ON c.assigned_employee_id=e.id AND c.status!='RESOLVED' WHERE e.active=1 GROUP BY e.id ORDER BY n DESC, e.name")],
        "reminders": [dict(r) for r in con.execute("SELECT state, COUNT(*) n FROM outbox GROUP BY state ORDER BY state")],
        "upcoming_deadlines": [dict(r) for r in con.execute(
            "SELECT c.id case_id, c.case_code, v.interpreted_utc, v.validation_status, v.date_only FROM cases c JOIN deadlines d ON d.case_id=c.id JOIN deadline_versions v ON v.deadline_id=d.id "
            "WHERE c.status!='RESOLVED' AND v.validation_status!='rejected' AND v.interpreted_utc>=? AND v.version=(SELECT MAX(version) FROM deadline_versions WHERE deadline_id=d.id) ORDER BY v.interpreted_utc LIMIT 8", (iso(now),))],
        "recent_events": [dict(r) for r in con.execute("SELECT ts_utc, actor, action, target, detail FROM audit_log ORDER BY id DESC LIMIT 10")],
    }


def _page(v) -> int:
    """Page number from a query string. Anything that is not a whole number means page 1."""
    try:
        return int(v or 1)
    except (TypeError, ValueError):
        return 1


def list_cases(con, q="", status="", assignee="", sort="created", direction="desc", page=1) -> dict:
    where, args = ["1=1"], []
    if q:
        like = f"%{q.strip()[:100]}%"
        where.append("(c.case_code LIKE ? OR c.subject LIKE ? OR EXISTS (SELECT 1 FROM case_emails ce JOIN emails em ON em.id=ce.email_id WHERE ce.case_id=c.id AND em.from_addr LIKE ?))")
        args += [like, like, like]
    if status in config.CONFIRMED.STATUSES:
        where.append("c.status=?")
        args.append(status)
    if assignee == "none":
        where.append("c.assigned_employee_id IS NULL")
    elif assignee.isdigit():
        where.append("c.assigned_employee_id=?")
        args.append(int(assignee))
    col = SORTS.get(sort, SORTS["created"])
    d = "ASC" if direction == "asc" else "DESC"
    base = f"FROM cases c LEFT JOIN employees e ON e.id=c.assigned_employee_id WHERE {' AND '.join(where)}"
    total = con.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, _page(page)), pages)
    rows = con.execute(f"SELECT c.*, e.name assignee_name {base} ORDER BY {col} {d}, c.id DESC LIMIT ? OFFSET ?", args + [PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
    return {"rows": [dict(r) for r in rows], "total": total, "page": page, "pages": pages}


def case_detail(con, case_id: int) -> dict | None:
    c = con.execute("SELECT c.*, e.name assignee_name, e.email assignee_email FROM cases c LEFT JOIN employees e ON e.id=c.assigned_employee_id WHERE c.id=?", (case_id,)).fetchone()
    if c is None:
        return None
    return {
        "case": dict(c),
        "emails": [dict(r) for r in con.execute("SELECT em.*, (SELECT COUNT(*) FROM deliveries d WHERE d.email_id=em.id) copies FROM case_emails ce JOIN emails em ON em.id=ce.email_id WHERE ce.case_id=? ORDER BY em.received_utc", (case_id,))],
        "events": [dict(r) for r in con.execute("SELECT * FROM case_events WHERE case_id=? ORDER BY id", (case_id,))],
        "notes": [dict(r) for r in con.execute("SELECT * FROM case_notes WHERE case_id=? ORDER BY id", (case_id,))],
        "assignments": [dict(r) for r in con.execute(
            "SELECT a.*, f.name from_name, t.name to_name FROM assignments a LEFT JOIN employees f ON f.id=a.from_employee_id LEFT JOIN employees t ON t.id=a.to_employee_id WHERE a.case_id=? ORDER BY a.id", (case_id,))],
        "deadlines": [dict(r) for r in con.execute(
            "SELECT d.id deadline_id, v.* FROM deadlines d JOIN deadline_versions v ON v.deadline_id=d.id WHERE d.case_id=? ORDER BY d.id, v.version", (case_id,))],
        "outbox": [dict(r) for r in con.execute("SELECT o.*, (SELECT group_concat(to_state || ' @ ' || ts_utc, ' > ') FROM outbox_events WHERE outbox_id=o.id) trail FROM outbox o WHERE o.case_id=? ORDER BY o.id", (case_id,))],
        "replies": [dict(r) for r in con.execute("SELECT * FROM replies WHERE case_id=? ORDER BY id", (case_id,))],
        "review": [dict(r) for r in con.execute("SELECT * FROM review_items WHERE case_id=? ORDER BY id", (case_id,))],
        "next_reminder": next_reminder(c),
    }


def next_reminder(c) -> dict | None:
    if c["status"] == "RESOLVED":
        return None
    base = parse_iso(c["sim_timer_start_utc"] or c["timer_start_utc"])
    due = schedule.due_time(base)
    return {"due_utc": iso(due), "send_at_utc": iso(schedule.next_send_time(due)), "delayed": schedule.next_send_time(due) != due}


def employees_view(con, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    out = []
    for e in con.execute("SELECT e.*, m.name manager_name FROM employees e LEFT JOIN employees m ON m.id=e.manager_id ORDER BY e.name"):
        one = lambda q, *a: con.execute(q, a).fetchone()[0]
        out.append({
            **dict(e),
            "open_cases": one("SELECT COUNT(*) FROM cases WHERE assigned_employee_id=? AND status!='RESOLVED'", e["id"]),
            "not_replied": one("SELECT COUNT(*) FROM cases WHERE assigned_employee_id=? AND status='NOT_REPLIED'", e["id"]),
            "in_progress": one("SELECT COUNT(*) FROM cases WHERE assigned_employee_id=? AND status='IN_PROGRESS'", e["id"]),
            "resolved": one("SELECT COUNT(*) FROM cases WHERE assigned_employee_id=? AND status='RESOLVED'", e["id"]),
            "oldest_open_since": one("SELECT MIN(timer_start_utc) FROM cases WHERE assigned_employee_id=? AND status!='RESOLVED'", e["id"]),
            "past_48h_no_update": one("SELECT COUNT(*) FROM cases WHERE assigned_employee_id=? AND status!='RESOLVED' AND timer_start_utc<=?", e["id"], iso(now - timedelta(hours=config.UNRESOLVED.OVERDUE_NO_REPLY_HOURS))),
            "reminders_simulated": one("SELECT COUNT(*) FROM outbox WHERE employee_id=?", e["id"]),
            "replies_accepted": one("SELECT COUNT(*) FROM replies WHERE accepted=1 AND lower(from_addr)=lower(?)", e["email"]),
            "replies_rejected": one("SELECT COUNT(*) FROM replies WHERE accepted=0 AND lower(from_addr)=lower(?)", e["email"]),
        })
    return out


def review_queue(con) -> dict:
    return {
        "items": [dict(r) for r in con.execute(
            "SELECT r.*, c.case_code FROM review_items r LEFT JOIN cases c ON c.id=r.case_id WHERE r.status='open' ORDER BY r.id")],
        "pending_deadlines": [dict(r) for r in con.execute(
            "SELECT d.id deadline_id, d.case_id, c.case_code, v.* FROM deadlines d JOIN cases c ON c.id=d.case_id JOIN deadline_versions v ON v.deadline_id=d.id "
            "WHERE v.validation_status='pending_review' AND v.version=(SELECT MAX(version) FROM deadline_versions WHERE deadline_id=d.id) ORDER BY v.id")],
        "bad_replies": [dict(r) for r in con.execute(
            "SELECT r.*, c.case_code FROM replies r LEFT JOIN cases c ON c.id=r.case_id WHERE r.accepted=0 ORDER BY r.id DESC LIMIT 25")],
        "needs_operator": [dict(r) for r in con.execute(
            "SELECT o.*, c.case_code FROM outbox o JOIN cases c ON c.id=o.case_id WHERE o.state='needs_operator' ORDER BY o.id DESC")],
    }


def audit_view(con, kind="audit", page=1, size=30) -> dict:
    tables = {
        "audit": ("SELECT id, ts_utc, actor, action, target, detail FROM audit_log", "id"),
        "cases": ("SELECT e.id, e.ts_utc, e.actor, e.kind action, c.case_code target, e.detail FROM case_events e JOIN cases c ON c.id=e.case_id", "e.id"),
        "assignments": ("SELECT a.id, a.ts_utc, a.actor, 'assignment' action, c.case_code target, COALESCE(f.name,'-') || ' -> ' || COALESCE(t.name,'-') detail FROM assignments a JOIN cases c ON c.id=a.case_id LEFT JOIN employees f ON f.id=a.from_employee_id LEFT JOIN employees t ON t.id=a.to_employee_id", "a.id"),
        "deadlines": ("SELECT v.id, v.created_utc ts_utc, COALESCE(v.approver,'(pending)') actor, v.source_kind || ' v' || v.version action, 'deadline ' || v.deadline_id target, v.validation_status || COALESCE(': ' || v.justification,'') detail FROM deadline_versions v", "v.id"),
        "reminders": ("SELECT x.id, x.ts_utc, 'system' actor, COALESCE(x.from_state,'-') || ' -> ' || x.to_state action, o.outbox_code target, x.note detail FROM outbox_events x JOIN outbox o ON o.id=x.outbox_id", "x.id"),
        "replies": ("SELECT id, created_utc ts_utc, from_addr actor, CASE accepted WHEN 1 THEN 'accepted' ELSE 'rejected' END action, message_id target, reason detail FROM replies", "id"),
    }
    sql, idcol = tables.get(kind, tables["audit"])
    total = con.execute(f"SELECT COUNT(*) FROM ({sql})").fetchone()[0]
    pages = max(1, -(-total // size))
    page = min(max(1, _page(page)), pages)
    rows = con.execute(f"SELECT * FROM ({sql}) ORDER BY id DESC LIMIT ? OFFSET ?", (size, (page - 1) * size)).fetchall()
    return {"kind": kind if kind in tables else "audit", "rows": [dict(r) for r in rows], "total": total, "page": page, "pages": pages, "kinds": list(tables)}


def health(con, now: datetime | None = None) -> dict:
    now = now or utcnow()
    try:
        con.execute("SELECT 1").fetchone()
        db_ok = True
    except Exception:
        db_ok = False
    jobs = [dict(r) for r in con.execute("SELECT * FROM job_runs ORDER BY id DESC LIMIT 15")]
    failed = [j for j in jobs if j["ok"] == 0]
    last_tick = con.execute("SELECT MAX(finished_utc) FROM job_runs WHERE job='scheduler_tick'").fetchone()[0]
    sync = [dict(r) for r in con.execute("SELECT * FROM sync_state")]
    return {
        "db_ok": db_ok,
        "migrations": [r[0] for r in con.execute("SELECT name FROM schema_migrations ORDER BY name")],
        "jobs": jobs, "failed_jobs": failed, "last_scheduler_tick": last_tick, "sync": sync,
        "settings": {r["key"]: r["value"] for r in con.execute("SELECT key,value FROM settings ORDER BY key")},
        "counts": {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("emails", "deliveries", "cases", "excluded_metadata", "outbox", "replies", "audit_log")},
        "open_cases_with_expiring_content": con.execute(
            "SELECT COUNT(*) FROM emails WHERE content_purged=0 AND received_utc<=? AND id IN (SELECT ce.email_id FROM case_emails ce JOIN cases c ON c.id=ce.case_id WHERE c.status!='RESOLVED')",
            (iso(now - timedelta(days=config.CONFIRMED.RETAIN_CUSTOMER_EMAIL_DAYS)),)).fetchone()[0],
        "budget": {"max": config.CONFIRMED.BUDGET_MAX_USD, "alerts": config.CONFIRMED.BUDGET_ALERTS_USD,
                   "stop_nonessential": config.CONFIRMED.BUDGET_STOP_NONESSENTIAL_USD,
                   "spent": con.execute("SELECT COALESCE(SUM(cost_usd),0) FROM api_usage").fetchone()[0]},
    }
