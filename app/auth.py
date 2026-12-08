"""Users, password hashing, server-side sessions, login rate limiting.
Passwords: werkzeug scrypt hashes, minimum 12 characters. Sessions: random token in an HttpOnly cookie; only its
SHA-256 lives in the database; idle timeout and absolute timeout are enforced on the server."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from werkzeug.security import check_password_hash, generate_password_hash

from . import config
from .db import audit, iso, parse_iso, tx, utcnow

IDLE_MINUTES = 30
ABSOLUTE_HOURS = 8
MAX_FAILS = 5
LOCK_MINUTES = 15
MIN_PASSWORD = 12
# a hash to burn time on unknown usernames so login time does not reveal which usernames exist
_DUMMY = generate_password_hash("dummy-password-for-timing")


class AuthError(Exception):
    pass


def hash_token(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def create_user(con, username: str, password: str, role: str, actor: str = "system") -> int:
    username = (username or "").strip().lower()
    if not username or len(username) > 64 or not all(c.isalnum() or c in "._-" for c in username):
        raise AuthError("username must be 1-64 characters: letters, digits, dot, dash, underscore")
    if role not in config.CONFIRMED.ROLES:
        raise AuthError("unknown role")
    if len(password or "") < MIN_PASSWORD:
        raise AuthError(f"password must be at least {MIN_PASSWORD} characters")
    with tx(con):
        try:
            uid = con.execute("INSERT INTO users(username,pw_hash,role,created_utc) VALUES (?,?,?,?)",
                              (username, generate_password_hash(password), role, iso(utcnow()))).lastrowid
        except Exception as e:
            if "UNIQUE" in str(e):
                raise AuthError("username already exists")
            raise
        audit(con, actor, "user_created", username, f"role={role}")
    return uid


def _recent_fails(con, key: str, now: datetime) -> int:
    return con.execute("SELECT COUNT(*) FROM login_attempts WHERE key=? AND ok=0 AND ts_utc>?", (key, iso(now - timedelta(minutes=LOCK_MINUTES)))).fetchone()[0]


def login(con, username: str, password: str, ip: str, now: datetime | None = None):
    """Returns (token, csrf). Rate limited per username and per IP. Generic error text."""
    now = now or utcnow()
    username = (username or "").strip().lower()[:64]
    keys = (f"u:{username}", f"ip:{ip}")
    if any(_recent_fails(con, k, now) >= MAX_FAILS for k in keys):
        audit(con, "anonymous", "login_blocked_rate_limit", username, f"ip={ip}", now)
        raise AuthError("Too many failed attempts. Try again later.")
    u = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    ok = check_password_hash(u["pw_hash"] if u else _DUMMY, password or "") and u is not None and u["active"]
    for k in keys:
        con.execute("INSERT INTO login_attempts(key,ts_utc,ok) VALUES (?,?,?)", (k, iso(now), int(bool(ok))))
    if not ok:
        audit(con, "anonymous", "login_failed", username, f"ip={ip}", now)
        raise AuthError("Invalid username or password.")
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with tx(con):
        con.execute("INSERT INTO sessions(token_hash,user_id,csrf,created_utc,last_seen_utc,expires_utc) VALUES (?,?,?,?,?,?)",
                    (hash_token(token), u["id"], csrf, iso(now), iso(now), iso(now + timedelta(hours=ABSOLUTE_HOURS))))
        audit(con, u["username"], "login_ok", username, f"ip={ip}", now)
    return token, csrf


def get_session(con, token: str | None, now: datetime | None = None):
    """Return a dict with user fields and csrf, or None. Enforces idle and absolute timeout on the server."""
    if not token:
        return None
    now = now or utcnow()
    s = con.execute("SELECT s.*, u.username, u.role, u.active, u.id uid FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=?",
                    (hash_token(token),)).fetchone()
    if s is None or not s["active"]:
        return None
    if parse_iso(s["expires_utc"]) <= now or parse_iso(s["last_seen_utc"]) + timedelta(minutes=IDLE_MINUTES) <= now:
        con.execute("DELETE FROM sessions WHERE token_hash=?", (s["token_hash"],))
        return None
    con.execute("UPDATE sessions SET last_seen_utc=? WHERE token_hash=?", (iso(now), s["token_hash"]))
    return {"user_id": s["uid"], "username": s["username"], "role": s["role"], "csrf": s["csrf"]}


def logout(con, token: str | None):
    if token:
        con.execute("DELETE FROM sessions WHERE token_hash=?", (hash_token(token),))


def csrf_ok(expected: str, given: str | None) -> bool:
    return bool(given) and hmac.compare_digest(expected, given)


# ---- permissions (backend enforced). Admin-only deadline review is CONFIRMED (C7). The rest are
# ASSUMPTION - NOT USER-CONFIRMED (D16, P2 to P4): conservative defaults, configurable below.
PERMISSIONS = {
    "view": ("Admin", "Reviewer", "Viewer"),
    "review_deadline": ("Admin",),            # C7 CONFIRMED
    "reopen_case": ("Admin",),                # C13 CONFIRMED
    "assign": ("Admin", "Reviewer"),          # ASSUMPTION (P2, P7)
    "note": ("Admin", "Reviewer"),            # ASSUMPTION
    "propose_deadline": ("Admin", "Reviewer"),# ASSUMPTION
    "resolve_review": ("Admin", "Reviewer"),  # ASSUMPTION (deadline items still Admin only)
    "manage_users": ("Admin",),               # ASSUMPTION
    "simulate": ("Admin",),                   # local simulation lab
    "cancel_outbox": ("Admin",),              # ASSUMPTION
}


def allowed(role: str, perm: str) -> bool:
    if perm == "assign" and role == "Reviewer" and not config.UNRESOLVED.REVIEWER_CAN_ASSIGN:
        return False
    return role in PERMISSIONS.get(perm, ())
