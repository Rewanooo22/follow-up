"""Retention (C11.1 to C11.6, CONFIRMED values). Deletion mechanics and metadata/audit duration are UNKNOWN (U1):
metadata and audit records are NEVER deleted by this code. Open case at the one-year point is U2 (UNRESOLVED):
default is to HOLD the content and warn, configurable with config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT."""
import os
import sqlite3
import time
from datetime import datetime, timedelta

from . import config
from .db import audit, iso, tx, utcnow

C = config.CONFIRMED


def cutoffs(now: datetime) -> dict:
    return {
        "customer_email": now - timedelta(days=C.RETAIN_CUSTOMER_EMAIL_DAYS),
        "outgoing": now - timedelta(days=C.RETAIN_OUTGOING_CONTENT_DAYS),
        "excluded_meta": now - timedelta(days=C.RETAIN_EXCLUDED_METADATA_DAYS),
        "job_logs": now - timedelta(days=C.RETAIN_JOB_LOG_DAYS),
        "backups": now - timedelta(days=C.RETAIN_BACKUP_DAYS),
    }


def run(con, now: datetime | None = None, actor: str = "system:retention") -> dict:
    now = now or utcnow()
    cut = cutoffs(now)
    out = {}
    with tx(con):
        open_clause = "" if config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT else \
            " AND id NOT IN (SELECT ce.email_id FROM case_emails ce JOIN cases c ON c.id=ce.case_id WHERE c.status!='RESOLVED')"
        held = con.execute("SELECT COUNT(*) FROM emails WHERE content_purged=0 AND received_utc<=? AND id IN "
                           "(SELECT ce.email_id FROM case_emails ce JOIN cases c ON c.id=ce.case_id WHERE c.status!='RESOLVED')", (iso(cut["customer_email"]),)).fetchone()[0]
        out["customer_email_content_purged"] = con.execute(
            "UPDATE emails SET body='', subject='[content deleted by retention]', content_purged=1 WHERE content_purged=0 AND received_utc<=?" + open_clause,
            (iso(cut["customer_email"]),)).rowcount
        out["open_case_content_held_u2"] = 0 if config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT else held
        out["outgoing_content_purged"] = con.execute(
            "UPDATE outbox SET body='', subject='[content deleted by retention]', content_purged=1 WHERE content_purged=0 AND intent_utc<=?",
            (iso(cut["outgoing"]),)).rowcount
        out["excluded_metadata_deleted"] = con.execute("DELETE FROM excluded_metadata WHERE received_utc<=?", (iso(cut["excluded_meta"]),)).rowcount
        out["job_logs_deleted"] = con.execute("DELETE FROM job_runs WHERE started_utc<=?", (iso(cut["job_logs"]),)).rowcount
        out["login_attempts_deleted"] = con.execute("DELETE FROM login_attempts WHERE ts_utc<=?", (iso(now - timedelta(days=1)),)).rowcount
        out["expired_sessions_deleted"] = con.execute("DELETE FROM sessions WHERE expires_utc<=?", (iso(now),)).rowcount
        audit(con, actor, "retention_run", None, str(out), now)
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
