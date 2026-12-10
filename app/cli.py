"""Command line: python -m app.cli <command>. Local only."""
import argparse
import json
import os
import sys

from . import auth, directory, jobs, outbox, retention, seed
from .config import DB_PATH
from .db import connect, init_db, utcnow
from .intake import run_source
from .mailsource import FolderSource, GmailSource


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("initdb", help="apply migrations")
    s = sub.add_parser("seed", help="create synthetic demo data and demo users")
    s.add_argument("--password", help="demo password (12+ chars). Default: random, printed once")
    u = sub.add_parser("create-user", help="create a dashboard user")
    u.add_argument("username"); u.add_argument("role"); u.add_argument("--password", required=True)
    sub.add_parser("tick", help="run the scheduler once (simulated reminders only)")
    i = sub.add_parser("ingest-dir", help="ingest synthetic .eml files from a local folder")
    i.add_argument("path")
    sub.add_parser("retention", help="run retention now")
    b = sub.add_parser("backup", help="make a backup copy")
    b.add_argument("--dir", default=os.environ.get("FU_BACKUP_DIR", "data/backups"), help="default: FU_BACKUP_DIR or data/backups")
    w = sub.add_parser("ai-worker", help="run the local AI analysis queue once (needs FU_AI_ENABLED=1); suggestions only")
    w.add_argument("--enqueue-new", action="store_true", help="first queue cases that have no analysis yet")
    w.add_argument("--max", type=int, default=10)
    # employee directory (who may answer reminders) and source mailboxes (company addresses that forward customer mail)
    e = sub.add_parser("employee-add", help="add an employee to the directory")
    e.add_argument("name"); e.add_argument("email")
    e.add_argument("--manager", help="manager's email (already in the directory); CC'd on reminders")
    e.add_argument("--is-manager", action="store_true")
    for cmd, hlp in (("employee-deactivate", "deactivate (revokes their open reminder codes)"), ("employee-activate", "re-activate")):
        sub.add_parser(cmd, help=hlp).add_argument("email")
    m = sub.add_parser("mailbox-add", help="map a company mailbox that forwards customer mail to an employee")
    m.add_argument("address"); m.add_argument("employee_email")
    sub.add_parser("directory", help="list employees and source mailboxes")
    # Gmail (read-only, off unless FU_GMAIL_ENABLED=1; see docs/GMAIL.md)
    ga = sub.add_parser("gmail-auth", help="one-time OAuth consent for gmail.readonly; stores the token file")
    ga.add_argument("--client-secrets", required=True, help="OAuth client JSON (Desktop app) from Google Cloud Console")
    ga.add_argument("--approved-by", required=True, help="who approved connecting Gmail, and when (recorded in the audit log)")
    ga.add_argument("--port", type=int, default=8765)
    sub.add_parser("gmail-sync", help="fetch new Gmail messages and run them through intake (scheduled)")
    gd = sub.add_parser("gmail-diagnose", help="TV1 evidence: how recent messages would be routed and authenticated; changes nothing")
    gd.add_argument("--limit", type=int, default=20)
    k = sub.add_parser("check", help="health check for monitoring: exit 0 if healthy, 2 if not (optionally alert a webhook)")
    k.add_argument("--webhook", default=os.environ.get("FU_ALERT_WEBHOOK", ""), help="https URL to POST a JSON alert to when unhealthy (default: FU_ALERT_WEBHOOK)")
    a = ap.parse_args(argv)
    con = connect(DB_PATH)
    init_db(con)
    if a.cmd == "initdb":
        print(f"database ready: {DB_PATH}")
    elif a.cmd == "seed":
        creds = seed.seed(con, a.password)
        print(json.dumps(creds or {"note": "users already exist; demo data added if missing"}, indent=2))
    elif a.cmd == "create-user":
        auth.create_user(con, a.username, a.password, a.role, "cli")
        print("created")
    elif a.cmd == "ai-worker":
        from .understanding import store

        def work():
            queued = store.enqueue_unanalysed(con) if a.enqueue_new else 0
            return {"queued": queued, **store.process_queue(con, a.max)}
        print(jobs.run_job(con, "ai_worker", work))
    elif a.cmd == "tick":
        print(jobs.run_job(con, "scheduler_tick", lambda: outbox.tick(con)))
    elif a.cmd == "ingest-dir":
        print(run_source(con, FolderSource(a.path)))
    elif a.cmd == "retention":
        print(jobs.run_job(con, "retention", lambda: retention.run(con)))
    elif a.cmd == "backup":
        print(jobs.run_job(con, "backup", lambda: retention.backup(con, a.dir)))
    elif a.cmd == "check":
        report = jobs.check(con)
        print(json.dumps(report, indent=2))
        if not report["ok"]:
            if a.webhook:
                try:
                    jobs.send_alert(a.webhook, report)
                except Exception as e:  # noqa: BLE001 - still exit non-zero so cron/systemd notice
                    print(f"alert webhook failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 2
    elif a.cmd == "employee-add":
        directory.add_employee(con, a.name, a.email, a.manager, a.is_manager)
        print("added")
    elif a.cmd in ("employee-deactivate", "employee-activate"):
        directory.set_active(con, a.email, a.cmd == "employee-activate")
        print("updated")
    elif a.cmd == "mailbox-add":
        directory.add_mailbox(con, a.address, a.employee_email)
        print("saved")
    elif a.cmd == "directory":
        print(json.dumps(directory.listing(con), indent=2))
    elif a.cmd == "gmail-auth":
        from .gmail_tools import authorize
        print("authorised (read-only):", authorize(con, a.client_secrets, a.approved_by, a.port))
    elif a.cmd == "gmail-sync":
        print(run_source(con, GmailSource(con)))
    elif a.cmd == "gmail-diagnose":
        from .gmail_tools import diagnose
        print(json.dumps(diagnose(con, GmailSource(con), a.limit), indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
