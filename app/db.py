"""Database helpers: connection, schema, settings, audit and case events."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

MIGRATIONS = os.path.join(os.path.dirname(__file__), "migrations")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    if path != ":memory:":
        os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, isolation_level=None, timeout=10)  # explicit transactions
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if path != ":memory:":
        con.execute("PRAGMA journal_mode = WAL")
    return con


def init_db(con: sqlite3.Connection) -> None:
    """Apply numbered migrations once each. Reproducible on a fresh database."""
    con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_utc TEXT NOT NULL)")
    done = {r[0] for r in con.execute("SELECT name FROM schema_migrations")}
    for fn in sorted(os.listdir(MIGRATIONS)):
        if fn.endswith(".sql") and fn not in done:
            with open(os.path.join(MIGRATIONS, fn), encoding="utf-8") as f:
                con.executescript(f.read())
            con.execute("INSERT INTO schema_migrations(name,applied_utc) VALUES (?,?)", (fn, iso(utcnow())))
    # Safe defaults: sending is OFF and the kill switch starts engaged (R15, R18). No real sender exists in this build.
    for k, v in (("sending_enabled", "0"), ("kill_switch", "1"), ("ai_enabled", "0"), ("tv1_passed", "0"), ("tv2_passed", "0")):
        con.execute("INSERT OR IGNORE INTO settings(key,value,updated_utc) VALUES (?,?,?)", (k, v, iso(utcnow())))


@contextmanager
def tx(con: sqlite3.Connection):
    """One database transaction. Rolls back on any exception."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def get_setting(con, key: str, default: str | None = None) -> str | None:
    r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(con, key: str, value: str, actor: str = "system") -> None:
    con.execute(
        "INSERT INTO settings(key,value,updated_utc) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_utc=excluded.updated_utc",
        (key, value, iso(utcnow())),
    )
    audit(con, actor, "setting_changed", key, f"value={value}")


def audit(con, actor: str, action: str, target: str | None = None, detail: str | None = None, now: datetime | None = None) -> None:
    con.execute(
        "INSERT INTO audit_log(ts_utc,actor,action,target,detail) VALUES (?,?,?,?,?)",
        (iso(now or utcnow()), actor, action, target, detail),
    )


def case_event(con, case_id: int, kind: str, actor: str, detail: str | None = None, now: datetime | None = None) -> None:
    con.execute(
        "INSERT INTO case_events(case_id,ts_utc,kind,actor,detail) VALUES (?,?,?,?,?)",
        (case_id, iso(now or utcnow()), kind, actor, detail),
    )


def fmt_local(ts_utc: str | None, with_time: bool = True) -> str:
    """Display only (C9: DD/MM/YYYY). Stored data stays UTC."""
    if not ts_utc:
        return ""
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(get_tz_name())
    dt = parse_iso(ts_utc).astimezone(tz)
    return dt.strftime(config.CONFIRMED.DATETIME_FORMAT if with_time else config.CONFIRMED.DATE_FORMAT)


def get_tz_name() -> str:
    return config.UNRESOLVED.TIMEZONE
