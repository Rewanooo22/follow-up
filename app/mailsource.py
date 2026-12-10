"""Mail sources: a local folder of .eml files, and the Gmail account (read-only).

GMAIL IS OFF BY DEFAULT AND READ-ONLY.
* Nothing connects unless FU_GMAIL_ENABLED=1 AND an OAuth token file exists. Turning it on is Phase 2 and needs Rory's
  explicit approval (R4, C14, C20). Zoho is never accessed (R2).
* The only OAuth scope requested or accepted is gmail.readonly. A token with any other scope is refused, so this code
  cannot change, label, delete or send mail even by mistake.
* The authorised account must be the confirmed one (C1, config.CONFIRMED.GMAIL_ACCOUNT); any other is refused.
* Raw messages are held in memory only and go straight to intake.ingest(), which filters and masks before storing.
"""
import base64
import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime, timezone

from . import config
from .db import iso, utcnow


class NotConnected(RuntimeError):
    pass


@dataclass
class RawMessage:
    provider_id: str      # unique id of this delivery copy at the source
    raw: bytes
    received_utc: datetime


class FolderSource:
    """Reads *.eml files from a local directory. The file name is the provider id. Never leaves the machine."""
    name = "local-folder"

    def __init__(self, path: str):
        self.path = path

    def fetch(self):
        if not os.path.isdir(self.path):
            raise FileNotFoundError(self.path)
        for fn in sorted(os.listdir(self.path)):
            if fn.lower().endswith(".eml"):
                fp = os.path.join(self.path, fn)
                with open(fp, "rb") as f:
                    raw = f.read()
                mtime = datetime.fromtimestamp(os.path.getmtime(fp), tz=timezone.utc)
                yield RawMessage(provider_id=f"file:{fn}", raw=raw, received_utc=mtime)


# ---- Gmail -------------------------------------------------------------------------------------------------------
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
API = "https://gmail.googleapis.com/gmail/v1/users/me"


def gmail_enabled(env=os.environ) -> bool:
    return env.get("FU_GMAIL_ENABLED", "0") == "1"


def token_path(env=os.environ) -> str:
    return env.get("FU_GMAIL_TOKEN_FILE", os.path.join(os.path.dirname(config.DB_PATH), "gmail-token.json"))


def expected_account(env=os.environ) -> str:
    return (env.get("FU_GMAIL_ACCOUNT") or config.CONFIRMED.GMAIL_ACCOUNT).strip().lower()


def load_credentials(path: str):
    """Load the stored OAuth token and insist on the read-only scope. Never prints or logs the token."""
    if not os.path.isfile(path):
        raise NotConnected(f"no Gmail token at {path}: run `python -m app.cli gmail-auth` first (needs approval, see docs/GMAIL.md)")
    mode = os.stat(path).st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise NotConnected(f"{path} is readable by other users: chmod 600 it")
    with open(path, encoding="utf-8") as f:
        info = json.load(f)
    scopes = info.get("scopes") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    if set(scopes) != {SCOPE}:
        raise NotConnected(f"the Gmail token must have exactly the gmail.readonly scope, it has: {sorted(scopes)}")
    from google.oauth2.credentials import Credentials
    return Credentials.from_authorized_user_info(info, [SCOPE])


class GmailSource:
    """Polls the Gmail account read-only. Each run lists recent messages, skips the ones already handed to intake
    (source_items), and yields the rest oldest first, as raw RFC 822 bytes with Gmail's receive time.

    session: anything with get(url, params=..., timeout=...) returning a response with status_code and json();
    by default a google-auth AuthorizedSession built from the token file. Tests pass a fake."""
    name = "gmail"

    def __init__(self, con, session=None, env=os.environ):
        if not gmail_enabled(env):
            raise NotConnected("Gmail is not enabled (FU_GMAIL_ENABLED is not 1). Phase 2 needs Rory's approval (gmail.readonly only).")
        self.con = con
        self.query = env.get("FU_GMAIL_QUERY", "newer_than:2d -in:chats")
        self.max_per_run = int(env.get("FU_GMAIL_MAX_PER_RUN", "200"))
        self.timeout = float(env.get("FU_GMAIL_TIMEOUT_S", "30"))
        if session is None:
            from google.auth.transport.requests import AuthorizedSession
            session = AuthorizedSession(load_credentials(token_path(env)))
        self.session = session
        self.account = expected_account(env)
        self._checked = False

    # -- HTTP --
    def _get(self, path: str, **params):
        r = self.session.get(f"{API}{path}", params=params, timeout=self.timeout)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise RuntimeError(f"Gmail API {path.split('/')[1]}: HTTP {r.status_code}")   # endpoint name only, no ids
        return r.json()

    def check_account(self) -> str:
        """The token must belong to the confirmed Gmail account (C1)."""
        prof = self._get("/profile") or {}
        got = (prof.get("emailAddress") or "").lower()
        if got != self.account:
            raise NotConnected(f"the Gmail token belongs to {got or 'an unknown account'}, expected {self.account}")
        self._checked = True
        return got

    def list_ids(self, limit: int = 2000) -> list[str]:
        """Message ids matching the query, newest first (Gmail's order)."""
        ids, token = [], None
        while len(ids) < limit:
            params = {"q": self.query, "maxResults": 500}
            if token:
                params["pageToken"] = token
            page = self._get("/messages", **params) or {}
            ids += [m["id"] for m in page.get("messages", [])]
            token = page.get("nextPageToken")
            if not token:
                break
        return ids[:limit]

    def get_raw(self, mid: str):
        """(raw bytes, received time) or None if the message disappeared in between."""
        m = self._get(f"/messages/{mid}", format="raw")
        if m is None:
            return None
        raw = base64.urlsafe_b64decode(m["raw"] + "=" * (-len(m["raw"]) % 4))
        received = datetime.fromtimestamp(int(m["internalDate"]) / 1000, tz=timezone.utc)
        return raw, received

    def _done(self, mid: str) -> bool:
        return self.con.execute("SELECT 1 FROM source_items WHERE source=? AND provider_id=?", (self.name, f"gmail:{mid}")).fetchone() is not None

    def fetch(self):
        if not self._checked:
            self.check_account()
        new = [i for i in self.list_ids() if not self._done(i)]
        for mid in reversed(new[-self.max_per_run:]):   # new is newest first: take the oldest batch, oldest first
            got = self.get_raw(mid)
            if got is None:
                continue
            raw, received = got
            yield RawMessage(provider_id=f"gmail:{mid}", raw=raw, received_utc=received)

    def mark_done(self, con, provider_id: str) -> None:
        """Called by intake.run_source after ingest() succeeded. A message that failed is retried next run."""
        con.execute("INSERT OR IGNORE INTO source_items(source,provider_id,done_utc) VALUES (?,?,?)", (self.name, provider_id, iso(utcnow())))
