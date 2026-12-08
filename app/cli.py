"""Command line: python -m app.cli <command>. Local only."""
import argparse
import json
import sys

from . import auth, outbox, retention, seed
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
    b.add_argument("--dir", default="data/backups")
    w = sub.add_parser("ai-worker", help="run the local AI analysis queue once (needs FU_AI_ENABLED=1); suggestions only")
    w.add_argument("--enqueue-new", action="store_true", help="first queue cases that have no analysis yet")
    w.add_argument("--max", type=int, default=10)
    sub.add_parser("gmail", help="(stub) always refuses: Gmail is not connected")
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
        if a.enqueue_new:
            print("queued:", store.enqueue_unanalysed(con))
        print(store.process_queue(con, a.max))
    elif a.cmd == "tick":
        print(outbox.tick(con))
    elif a.cmd == "ingest-dir":
        print(run_source(con, FolderSource(a.path)))
    elif a.cmd == "retention":
        print(retention.run(con))
    elif a.cmd == "backup":
        print(retention.backup(con, a.dir))
    elif a.cmd == "gmail":
        GmailSource()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
