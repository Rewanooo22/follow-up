"""Scheduled jobs and the health check that watches them.

Every scheduled command (tick, retention, backup, ai-worker) runs through run_job(), which records a row in job_runs
(start, finish, ok, short detail). The Health page and check() read those rows, so a job that stopped running, or keeps
failing, is visible and can raise an alert. Nothing here schedules anything: the operating system does (systemd timer,
cron or Windows Task Scheduler; see docs/DEPLOY.md). Nothing here sends email.
"""
import json
import os
import urllib.request
from datetime import datetime, timedelta

from .db import audit, iso, parse_iso, utcnow


def run_job(con, name: str, fn):
    """Run fn() and record it in job_runs. Re-raises after recording a failure, so the caller (and systemd/cron)
    sees a non-zero exit. The detail is a short summary: never email content."""
    started = utcnow()
    jid = con.execute("INSERT INTO job_runs(job,started_utc) VALUES (?,?)", (name, iso(started))).lastrowid
    try:
        result = fn()
    except Exception as e:
        if con.in_transaction:
            con.execute("ROLLBACK")
        con.execute("UPDATE job_runs SET finished_utc=?, ok=0, detail=? WHERE id=?", (iso(utcnow()), f"{type(e).__name__}: {e}"[:500], jid))
        audit(con, "system:scheduler", "job_failed", name, type(e).__name__)
        raise
    con.execute("UPDATE job_runs SET finished_utc=?, ok=1, detail=? WHERE id=?", (iso(utcnow()), json.dumps(result, default=str)[:2000], jid))
    return result


# Each scheduled job and how old its last SUCCESSFUL run may be before check() complains.
# Defaults match docs/DEPLOY.md: tick every 5 minutes, retention and backup daily. Override with env vars (minutes).
def _limits() -> dict:
    lim = {
        "scheduler_tick": int(os.environ.get("FU_CHECK_TICK_MAX_MIN", "20")),
        "retention": int(os.environ.get("FU_CHECK_RETENTION_MAX_MIN", str(26 * 60))),
        "backup": int(os.environ.get("FU_CHECK_BACKUP_MAX_MIN", str(26 * 60))),
    }
    if os.environ.get("FU_GMAIL_ENABLED", "0") == "1":   # run_source records Gmail polls as job "sync:gmail"
        lim["sync:gmail"] = int(os.environ.get("FU_CHECK_GMAIL_MAX_MIN", "20"))
    return lim


def check(con, now: datetime | None = None) -> dict:
    """Is the system healthy? Returns {"ok": bool, "problems": [...]} with short, content-free descriptions.
    Problems: database unreadable, a scheduled job never ran or is overdue, a job failed in the last 24 hours,
    a mail source reported an error after its last success."""
    now = now or utcnow()
    problems = []
    try:
        con.execute("SELECT 1").fetchone()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "checked_utc": iso(now), "problems": [f"database unreadable: {type(e).__name__}"]}
    for job, max_min in _limits().items():
        last = con.execute("SELECT MAX(finished_utc) FROM job_runs WHERE job=? AND ok=1", (job,)).fetchone()[0]
        if last is None:
            problems.append(f"{job}: has never completed")
        elif parse_iso(last) < now - timedelta(minutes=max_min):
            problems.append(f"{job}: last success {last}, older than {max_min} minutes")
    # the LATEST finished run of each job failed (an older failure followed by a success is no longer a problem)
    for r in con.execute("SELECT j.job, j.started_utc, j.detail FROM job_runs j WHERE j.ok=0 AND j.started_utc>=? AND j.id="
                         "(SELECT MAX(id) FROM job_runs WHERE job=j.job AND finished_utc IS NOT NULL) ORDER BY j.id DESC LIMIT 5",
                         (iso(now - timedelta(hours=24)),)):
        problems.append(f"{r['job']}: last run failed at {r['started_utc']}: {(r['detail'] or '')[:200]}")
    # a job that started more than an hour ago and never finished was killed or is hung
    for r in con.execute("SELECT job, started_utc FROM job_runs WHERE finished_utc IS NULL AND started_utc<=? ORDER BY id DESC LIMIT 5",
                         (iso(now - timedelta(hours=1)),)):
        problems.append(f"{r['job']}: started at {r['started_utc']} and never finished")
    n_err = con.execute("SELECT COUNT(*) FROM audit_log WHERE action='ingest_error' AND ts_utc>=?", (iso(now - timedelta(hours=24)),)).fetchone()[0]
    if n_err:
        problems.append(f"intake: {n_err} message(s) failed to import in the last 24 hours (audit log, action ingest_error); they are retried")
    for s in con.execute("SELECT * FROM sync_state WHERE last_error_utc IS NOT NULL AND (last_ok_utc IS NULL OR last_error_utc>last_ok_utc)"):
        problems.append(f"mail source {s['source']}: error at {s['last_error_utc']}: {(s['last_error'] or '')[:200]}")
    return {"ok": not problems, "checked_utc": iso(now), "problems": problems}


def send_alert(url: str, report: dict, timeout: float = 10.0) -> None:
    """POST the check report as JSON to a webhook (Slack, Teams, ntfy, a monitoring tool...). Opt-in: only when
    FU_ALERT_WEBHOOK or --webhook is set. The report holds job names, times and error class names, never email text."""
    if not url.lower().startswith("https://"):
        raise ValueError("the alert webhook must be an https:// URL")
    text = "Follow-up Monitor health check FAILED:\n" + "\n".join("- " + p for p in report["problems"])
    body = json.dumps({"text": text, **report}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - https enforced above
        r.read()
