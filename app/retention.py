"""Retention (C11.1 to C11.6, CONFIRMED values). Deletion mechanics and metadata/audit duration are UNKNOWN (U1):
metadata and audit records are NEVER deleted by this code. Open case at the one-year point is U2 (UNRESOLVED):
default is to HOLD the content and warn, configurable with config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT."""
import os
import sqlite3
import time
from datetime import datetime, timedelta

from . import config
from .db import audit, iso, utcnow

C = config.CONFIRMED


def cutoffs(now: datetime) -> dict:
    return {
        "customer_email": now - timedelta(days=C.RETAIN_CUSTOMER_EMAIL_DAYS),
        "outgoing": now - timedelta(days=C.RETAIN_OUTGOING_CONTENT_DAYS),
        "excluded_meta": now - timedelta(days=C.RETAIN_EXCLUDED_METADATA_DAYS),
        "job_logs": now - timedelta(days=C.RETAIN_JOB_LOG_DAYS),
        "backups": now - timedelta(days=C.RETAIN_BACKUP_DAYS),
    }


PURGED_SUBJECT = "[content deleted by retention]"


def run(con, now: datetime | None = None, actor: str = "system:retention", dry_run: bool = False) -> dict:
    """dry_run=True does the same work inside a transaction, reports the counts, then ROLLS BACK: nothing changes
    except one audit row saying a dry run happened. The Simulation Lab uses only the dry run."""
    now = now or utcnow()
    cut = cutoffs(now)
    out = {}
    con.execute("BEGIN IMMEDIATE")
    try:
        open_clause = "" if config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT else \
            " AND id NOT IN (SELECT ce.email_id FROM case_emails ce JOIN cases c ON c.id=ce.case_id WHERE c.status!='RESOLVED')"
        held = con.execute("SELECT COUNT(*) FROM emails WHERE content_purged=0 AND received_utc<=? AND id IN "
                           "(SELECT ce.email_id FROM case_emails ce JOIN cases c ON c.id=ce.case_id WHERE c.status!='RESOLVED')", (iso(cut["customer_email"]),)).fetchone()[0]
        out["customer_email_content_purged"] = con.execute(
            "UPDATE emails SET body='', subject=?, content_purged=1 WHERE content_purged=0 AND received_utc<=?" + open_clause,
            (PURGED_SUBJECT, iso(cut["customer_email"]))).rowcount
        out["open_case_content_held_u2"] = 0 if config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT else held
        out["outgoing_content_purged"] = con.execute(
            "UPDATE outbox SET body='', subject=?, content_purged=1 WHERE content_purged=0 AND intent_utc<=?",
            (PURGED_SUBJECT, iso(cut["outgoing"]))).rowcount
        out["excluded_metadata_deleted"] = con.execute("DELETE FROM excluded_metadata WHERE received_utc<=?", (iso(cut["excluded_meta"]),)).rowcount
        out["job_logs_deleted"] = con.execute("DELETE FROM job_runs WHERE started_utc<=?", (iso(cut["job_logs"]),)).rowcount
        out["login_attempts_deleted"] = con.execute("DELETE FROM login_attempts WHERE ts_utc<=?", (iso(now - timedelta(days=1)),)).rowcount
        # ids of mail already imported (no content). Kept well beyond the Gmail polling window (default 2 days).
        out["source_items_deleted"] = con.execute("DELETE FROM source_items WHERE done_utc<=?", (iso(now - timedelta(days=30)),)).rowcount
        out["expired_sessions_deleted"] = con.execute("DELETE FROM sessions WHERE expires_utc<=?", (iso(now),)).rowcount
        # AI results quote email text (evidence), so they expire with it (C11.1): when any email of the case has been
        # purged, or when the analysis itself is older than the customer-content limit. Rows stay (no delete), only content goes.
        out["ai_results_purged"] = con.execute(
            "UPDATE email_understanding SET result_json=NULL, status='skipped', error='content_purged_by_retention' "
            "WHERE result_json IS NOT NULL AND (created_utc<=? OR case_id IN "
            "(SELECT ce.case_id FROM case_emails ce JOIN emails e ON e.id=ce.email_id WHERE e.content_purged=1))",
            (iso(cut["customer_email"]),)).rowcount
        # the case subject is a copy of the customer's subject: it goes once every email of the case is purged
        out["case_subjects_purged"] = con.execute(
            "UPDATE cases SET subject=? WHERE COALESCE(subject,'')<>? "
            "AND EXISTS (SELECT 1 FROM case_emails ce WHERE ce.case_id=cases.id) "
            "AND NOT EXISTS (SELECT 1 FROM case_emails ce JOIN emails e ON e.id=ce.email_id WHERE ce.case_id=cases.id AND e.content_purged=0)",
            (PURGED_SUBJECT, PURGED_SUBJECT)).rowcount
        if dry_run:
            con.execute("ROLLBACK")
        else:
            audit(con, actor, "retention_run", None, str(out), now)
            con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    if dry_run:
        out["dry_run"] = True
        audit(con, actor, "retention_dry_run", None, f"virtual_now={iso(now)} {out}")
    return out


def backup(con, directory: str, now: datetime | None = None) -> dict:
    """Consistent copy using SQLite's online backup API, then prune copies older than 30 days (C11.5).
    Restore is a file copy; tests/test_retention.py restores one and checks it. Backups hold the same data as the DB."""
    now = now or utcnow()
    os.makedirs(directory, exist_ok=True)
    name = f"followup-{now.strftime('%Y%m%dT%H%M%SZ')}.db"
    path = os.path.join(directory, name)
    dst = sqlite3.connect(path)
    try:
        con.backup(dst)
    finally:
        dst.close()
    os.chmod(path, 0o600)
    removed = 0
    limit = (now - timedelta(days=C.RETAIN_BACKUP_DAYS)).timestamp()
    for fn in os.listdir(directory):
        fp = os.path.join(directory, fn)
        if fn.startswith("followup-") and fn.endswith(".db") and os.path.getmtime(fp) < limit:
            os.remove(fp)
            removed += 1
    return {"backup": path, "pruned": removed}
