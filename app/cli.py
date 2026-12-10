"""Command line: python -m app.cli <command>. Local only."""
import argparse
import json
import os
import sys

from . import auth, jobs, outbox, retention, seed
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
    sub.add_parser("gmail", help="(stub) always refuses: Gmail is not connected")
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
    elif a.cmd == "gmail":
        GmailSource()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
