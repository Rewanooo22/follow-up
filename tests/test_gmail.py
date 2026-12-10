"""Gmail read-only source, the one-time authorisation, the TV1 diagnosis and the employee directory.

No test talks to Google. FakeGmail answers the three REST calls the source makes (profile, messages.list,
messages.get?format=raw) with real RFC 822 bytes built by app.synthetic, so everything after the HTTP layer
(parsing, filtering, masking, routing, reply validation, dedupe) is the real code path."""
import base64
import json
import os
import stat
from datetime import timedelta

import pytest

from app import cases, db, directory, intake, jobs, retention, synthetic
from app.cases import RuleError
from app.db import iso, utcnow
from app.gmail_tools import authorize, diagnose
from app.mailsource import SCOPE, GmailSource, NotConnected, load_credentials

from .test_integration import make_confirmed_reminder

D = synthetic.COMPANY_DOMAIN
ACCOUNT = "followup.operations0@gmail.com"
ON = {"FU_GMAIL_ENABLED": "1"}


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class FakeGmail:
    """Messages are stored newest first, like Gmail returns them."""
    def __init__(self, account=ACCOUNT, page_size=2):
        self.account, self.page_size = account, page_size
        self.msgs = []           # [(id, raw, internal_ms)]
        self.gone = set()        # listed but 404 on get
        self.fail = None         # HTTP status to return for everything
        self.gets = []

    def add(self, mid, raw, when=None):
        when = when or utcnow()
        self.msgs.insert(0, (mid, raw, int(when.timestamp() * 1000)))

    def get(self, url, params=None, timeout=None):
        assert url.startswith("https://gmail.googleapis.com/gmail/v1/users/me/")
        if self.fail:
            return Resp(self.fail)
        path = url.split("/users/me", 1)[1]
        if path == "/profile":
            return Resp(200, {"emailAddress": self.account, "historyId": "1"})
        if path == "/messages":
            start = int(params.get("pageToken") or 0)
            page = self.msgs[start:start + self.page_size]
            body = {"messages": [{"id": m[0], "threadId": m[0]} for m in page]}
            if start + self.page_size < len(self.msgs):
                body["nextPageToken"] = str(start + self.page_size)
            return Resp(200, body)
        mid = path.split("/")[2]
        assert params == {"format": "raw"}
        self.gets.append(mid)
        for i, raw, ms in self.msgs:
            if i == mid and i not in self.gone:
                return Resp(200, {"id": i, "raw": base64.urlsafe_b64encode(raw).decode().rstrip("="), "internalDate": str(ms)})
        return Resp(404)


def cust_raw(subject="Where is my order", body="Please update me", frm="cust@example.com", **kw):
    return synthetic.build(frm, [f"orders@{D}", ACCOUNT], subject, body, **kw)[0]


# ---- switched off, credentials -------------------------------------------------------------------------------------
def test_off_unless_enabled(seeded):
    with pytest.raises(NotConnected, match="not enabled"):
        GmailSource(seeded, session=FakeGmail(), env={})


def _token(tmp_path, scopes, mode=0o600):
    p = tmp_path / "tok.json"
    p.write_text(json.dumps({"token": "t", "refresh_token": "r", "client_id": "c", "client_secret": "s",
                             "token_uri": "https://oauth2.googleapis.com/token", "scopes": scopes}))
    os.chmod(p, mode)
    return str(p)


def test_token_must_exist_be_private_and_read_only(tmp_path):
    with pytest.raises(NotConnected, match="no Gmail token"):
        load_credentials(str(tmp_path / "missing.json"))
    with pytest.raises(NotConnected, match="readable by other users"):
        load_credentials(_token(tmp_path, [SCOPE], 0o644))
    with pytest.raises(NotConnected, match="exactly the gmail.readonly scope"):
        load_credentials(_token(tmp_path, [SCOPE, "https://www.googleapis.com/auth/gmail.send"]))
    with pytest.raises(NotConnected, match="exactly the gmail.readonly scope"):
        load_credentials(_token(tmp_path, ["https://mail.google.com/"]))
    assert load_credentials(_token(tmp_path, [SCOPE])).scopes == [SCOPE]


def test_wrong_account_is_refused(seeded):
    src = GmailSource(seeded, session=FakeGmail(account="someone.else@gmail.com"), env=ON)
    with pytest.raises(NotConnected, match="expected followup.operations0@gmail.com"):
        list(src.fetch())


# ---- polling -------------------------------------------------------------------------------------------------------
def test_new_mail_becomes_cases_once_oldest_first(seeded):
    g = FakeGmail()
    t0 = utcnow() - timedelta(minutes=30)
    g.add("m1", cust_raw("First", message_id="m1@x"), t0)
    g.add("m2", cust_raw("Second", frm="other@example.com", message_id="m2@x"), t0 + timedelta(minutes=5))
    g.add("m3", cust_raw("Gone"), t0 + timedelta(minutes=6))
    g.gone.add("m3")                                                   # deleted between list and get: skipped
    src = GmailSource(seeded, session=g, env=ON)
    stats = intake.run_source(seeded, src)
    assert stats["case_created"] == 2 and stats["errors"] == 0
    subjects = [r[0] for r in seeded.execute("SELECT subject FROM cases ORDER BY id DESC LIMIT 2")]
    assert subjects == ["Second", "First"]                             # created in arrival order
    rec = seeded.execute("SELECT received_utc FROM deliveries WHERE provider_id='gmail:m1'").fetchone()[0]
    assert rec == iso(t0)                                              # Gmail's receive time, not the poll time
    g.gets.clear()
    again = intake.run_source(seeded, GmailSource(seeded, session=g, env=ON))
    assert again["ok"] == 0 and g.gets == ["m3"]                       # nothing re-downloaded except the missing one


def test_card_numbers_are_masked_before_storage(seeded):
    g = FakeGmail()
    g.add("c1", cust_raw("Payment", "my card 4111 1111 1111 1111 was charged twice", message_id="c1@x"))
    intake.run_source(seeded, GmailSource(seeded, session=g, env=ON))
    body = seeded.execute("SELECT body FROM emails WHERE message_id='c1@x'").fetchone()[0]
    assert "4111" not in body and "[MASKED-CARD]" in body


def test_max_per_run_takes_the_oldest_batch(seeded):
    g = FakeGmail(page_size=10)
    base = utcnow() - timedelta(hours=1)
    for i in range(5):
        g.add(f"b{i}", cust_raw(f"Batch {i}", frm=f"c{i}@example.com", message_id=f"b{i}@x"), base + timedelta(minutes=i))
    env = {**ON, "FU_GMAIL_MAX_PER_RUN": "2"}
    intake.run_source(seeded, GmailSource(seeded, session=g, env=env))
    assert [r[0] for r in seeded.execute("SELECT provider_id FROM source_items ORDER BY rowid")] == ["gmail:b0", "gmail:b1"]
    intake.run_source(seeded, GmailSource(seeded, session=g, env=env))
    intake.run_source(seeded, GmailSource(seeded, session=g, env=env))
    assert seeded.execute("SELECT COUNT(*) FROM source_items").fetchone()[0] == 5


def test_api_failure_is_recorded_and_alerted(seeded, monkeypatch):
    monkeypatch.setenv("FU_GMAIL_ENABLED", "1")
    g = FakeGmail()
    src = GmailSource(seeded, session=g, env=ON)
    src.check_account()
    g.fail = 503
    with pytest.raises(RuntimeError, match="HTTP 503"):
        intake.run_source(seeded, src)
    st = seeded.execute("SELECT * FROM sync_state WHERE source='gmail'").fetchone()
    assert "HTTP 503" in st["last_error"]
    probs = jobs.check(seeded)["problems"]
    assert any(p.startswith("mail source gmail") for p in probs)
    assert any(p.startswith("sync:gmail") for p in probs)             # the Gmail poll is watched once enabled


def test_a_message_that_fails_to_import_is_retried(seeded, monkeypatch):
    g = FakeGmail()
    g.add("e1", cust_raw("Retry me", message_id="e1@x"))
    real = intake.ingest
    monkeypatch.setattr(intake, "ingest", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    assert intake.run_source(seeded, GmailSource(seeded, session=g, env=ON))["errors"] == 1
    assert seeded.execute("SELECT COUNT(*) FROM source_items").fetchone()[0] == 0
    detail = seeded.execute("SELECT detail FROM audit_log WHERE action='ingest_error'").fetchone()[0]
    assert detail == "OSError"                                         # error class only, never message text
    assert any("failed to import" in p for p in jobs.check(seeded)["problems"])
    monkeypatch.setattr(intake, "ingest", real)
    assert intake.run_source(seeded, GmailSource(seeded, session=g, env=ON))["case_created"] == 1


def test_employee_reply_over_gmail_updates_the_case(seeded):
    g = FakeGmail()
    g.add("r0", cust_raw("Need a quote", message_id="r0@x"))
    intake.run_source(seeded, GmailSource(seeded, session=g, env=ON))
    cid = seeded.execute("SELECT ce.case_id FROM case_emails ce JOIN emails e ON e.id=ce.email_id WHERE e.message_id='r0@x'").fetchone()[0]
    _, token = make_confirmed_reminder(seeded, cid)
    code = seeded.execute("SELECT case_code FROM cases WHERE id=?", (cid,)).fetchone()[0]
    raw, _ = synthetic.build(f"omar@{D}", [ACCOUNT], f"Re: [{code}] [REF:{token}]", f"IN_PROGRESS\n\nCase ID: {code}\n",
                             auth_results=synthetic.good_auth())
    g.add("r1", raw, utcnow() + timedelta(hours=201))
    stats = intake.run_source(seeded, GmailSource(seeded, session=g, env=ON))
    assert stats.get("reply_accepted") == 1
    assert seeded.execute("SELECT status FROM cases WHERE id=?", (cid,)).fetchone()[0] == "IN_PROGRESS"


# ---- authorisation -----------------------------------------------------------------------------------------------------
class FakeCreds:
    def __init__(self, scopes):
        self.scopes = self.granted_scopes = scopes

    def to_json(self):
        return json.dumps({"refresh_token": "r", "scopes": self.scopes})


class FakeFlow:
    def __init__(self, creds):
        self.creds, self.kw = creds, None

    def run_local_server(self, **kw):
        self.kw = kw
        return self.creds


def _auth(seeded, tmp_path, scopes=(SCOPE,), account=ACCOUNT, approved="Rory, 2026-12-10", env=None):
    flow = FakeFlow(FakeCreds(list(scopes)))
    env = env if env is not None else {**ON, "FU_GMAIL_TOKEN_FILE": str(tmp_path / "t" / "gmail-token.json")}
    out = authorize(seeded, "secrets.json", approved, env=env, flow_factory=lambda: flow,
                    session_factory=lambda c: FakeGmail(account=account))
    return out, flow, tmp_path / "t" / "gmail-token.json"


def test_authorize_stores_a_private_read_only_token_and_records_the_approval(seeded, tmp_path):
    acct, flow, tok = _auth(seeded, tmp_path)
    assert acct == ACCOUNT
    assert flow.kw["bind_addr"] == "127.0.0.1" and flow.kw["open_browser"] is False
    assert stat.S_IMODE(os.stat(tok).st_mode) == 0o600
    assert json.loads(tok.read_text())["scopes"] == [SCOPE]
    assert seeded.execute("SELECT value FROM settings WHERE key='gmail_approved_by'").fetchone()[0] == "Rory, 2026-12-10"
    row = seeded.execute("SELECT detail FROM audit_log WHERE action='gmail_authorized'").fetchone()[0]
    assert "gmail.readonly" in row and "refresh" not in row


@pytest.mark.parametrize("kw,needle", [
    ({"scopes": (SCOPE, "https://www.googleapis.com/auth/gmail.modify")}, "only gmail.readonly"),
    ({"account": "wrong@gmail.com"}, "expected followup.operations0"),
    ({"approved": ""}, "--approved-by"),
    ({"env": {}}, "FU_GMAIL_ENABLED"),
])
def test_authorize_refuses_and_saves_nothing(seeded, tmp_path, kw, needle):
    with pytest.raises(NotConnected, match=needle):
        _auth(seeded, tmp_path, **kw)
    assert not (tmp_path / "t" / "gmail-token.json").exists()


# ---- TV1 diagnosis ---------------------------------------------------------------------------------------------------
def test_diagnose_reports_routing_and_auth_without_content(seeded):
    g = FakeGmail(page_size=10)
    g.add("d1", cust_raw("Secret subject line", "secret body text", message_id="d1@x"))
    g.add("d2", synthetic.build(f"omar@{D}", [ACCOUNT], "Re: [C-000001] [REF:AAAAAAAAAAAAAAAA]", "REPLIED\n",
                                auth_results=synthetic.good_auth())[0])
    g.add("d3", synthetic.build(f"omar@{D}", [ACCOUNT], "hello", "REPLIED\n", auth_results=synthetic.bad_auth())[0])
    before = seeded.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    out = diagnose(seeded, GmailSource(seeded, session=g, env=ON), limit=10)
    text = json.dumps(out)
    assert "Secret subject" not in text and "secret body" not in text and "omar@" not in text and "cust@" not in text
    s = out["summary"]
    assert s["messages_checked"] == 3 and s["from_company_domain"] == 2 and s["company_auth_would_pass"] == 1
    assert s["routes"] == {"customer_email": 1, "reply_candidate": 2}
    assert s["customer_mail_with_source_mailbox"] == 1
    assert seeded.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == before      # wrote nothing
    assert seeded.execute("SELECT COUNT(*) FROM emails WHERE message_id='d1@x'").fetchone()[0] == 0


# ---- employee directory -------------------------------------------------------------------------------------------------
def test_directory_add_manager_mailbox_and_deactivate(con):
    directory.add_employee(con, "Mona Manager", "Mona@Company.example", is_manager=True)
    directory.add_employee(con, "Sami Staff", "sami@company.example", manager_email="mona@company.example")
    directory.add_mailbox(con, "Sales@Company.example", "sami@company.example")
    lst = directory.listing(con)
    sami = next(e for e in lst["employees"] if e["email"] == "sami@company.example")
    assert sami["manager"] == "mona@company.example" and lst["mailboxes"] == [{"address": "sales@company.example", "employee": "sami@company.example"}]
    with pytest.raises(RuleError, match="already"):
        directory.add_employee(con, "Again", "SAMI@company.example")
    with pytest.raises(RuleError, match="not an email"):
        directory.add_employee(con, "Bad", "not-an-address")
    with pytest.raises(RuleError, match="no employee"):
        directory.add_mailbox(con, "x@company.example", "ghost@company.example")
    sid = con.execute("SELECT id FROM employees WHERE email='sami@company.example'").fetchone()[0]
    con.execute("INSERT INTO cases(case_code,status,created_utc,timer_start_utc) VALUES ('C-000001','NOT_REPLIED',?,?)", (iso(utcnow()), iso(utcnow())))
    con.execute("INSERT INTO refs(ref_hash,case_id,employee_id,state,created_utc) VALUES ('h',1,?,'active',?)", (sid, iso(utcnow())))
    directory.set_active(con, "sami@company.example", False)
    assert con.execute("SELECT state FROM refs").fetchone()[0] == "revoked"
    assert con.execute("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'employee_%' OR action='source_mailbox_set'").fetchone()[0] == 4


def test_retention_prunes_old_source_items(con):
    con.execute("INSERT INTO source_items VALUES ('gmail','gmail:old',?)", (iso(utcnow() - timedelta(days=31)),))
    con.execute("INSERT INTO source_items VALUES ('gmail','gmail:new',?)", (iso(utcnow()),))
    assert retention.run(con)["source_items_deleted"] == 1
    assert [r[0] for r in con.execute("SELECT provider_id FROM source_items")] == ["gmail:new"]
