"""Web-layer tests: authentication, sessions, CSRF, RBAC, input handling, and one full end-to-end journey.

Everything here runs against the real Flask app over the test client, with the real database, real sessions and
real permission checks. No route is mocked and no check is stubbed out.
"""
import re
from datetime import timedelta

import pytest

from app import auth, config, db, synthetic
from app.db import iso, utcnow

PW = "demo-password-1234"
D = synthetic.COMPANY_DOMAIN


# ---- helpers ----------------------------------------------------------------------------------------------
def _form_csrf(client) -> str:
    page = client.get("/login").get_data(as_text=True)
    m = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert m, "login page must carry a CSRF token"
    return m.group(1)


def login_as(app, user, password=PW):
    c = app.test_client()
    r = c.post("/login", data={"username": user, "password": password, "csrf_token": _form_csrf(c)})
    assert r.status_code == 302, r.get_data(as_text=True)[:300]
    c.csrf = c.get("/api/v1/me").get_json()["csrf_token"]
    return c


def post(c, url, **data):
    """Form POST with a valid CSRF token."""
    data.setdefault("csrf_token", c.csrf)
    return c.post(url, data=data)


def jpost(c, url, **data):
    """JSON POST with a valid CSRF token in the header (the API path)."""
    return c.post(url, json=data, headers={"X-CSRF-Token": c.csrf})


def conn(app):
    return db.connect(app.config["DB_PATH"])


def one(app, sql, args=()):
    c = conn(app)
    try:
        return c.execute(sql, args).fetchone()
    finally:
        c.close()


def count(app, sql, args=()):
    return one(app, sql, args)[0]


# ---- authentication and sessions --------------------------------------------------------------------------
def test_unauthenticated_pages_redirect_to_login(web):
    c = web["app"].test_client()
    for path in ("/", "/cases", "/employees", "/review", "/audit", "/health", "/settings", "/simulation"):
        r = c.get(path)
        assert r.status_code == 302, path
        assert "/login" in r.headers["Location"], path


def test_unauthenticated_api_is_401_json(web):
    c = web["app"].test_client()
    for path in ("/api/v1/me", "/api/v1/cases", "/api/v1/overview", "/api/v1/health", "/api/v1/review"):
        r = c.get(path)
        assert r.status_code == 401, path
        assert r.get_json()["error"]


def test_login_rejects_wrong_password_and_sets_no_session(web):
    app = web["app"]
    c = app.test_client()
    r = c.post("/login", data={"username": "admin", "password": "wrong-password-x", "csrf_token": _form_csrf(c)})
    assert r.status_code == 401
    assert "fu_session" not in r.headers.getlist("Set-Cookie")[0] if r.headers.getlist("Set-Cookie") else True
    assert c.get("/api/v1/me").status_code == 401


def test_login_rejects_missing_login_csrf(web):
    c = web["app"].test_client()
    r = c.post("/login", data={"username": "admin", "password": PW, "csrf_token": "not-the-cookie"})
    assert r.status_code == 400
    assert c.get("/api/v1/me").status_code == 401


def test_unknown_user_and_wrong_password_are_indistinguishable(web):
    c = web["app"].test_client()
    a = c.post("/login", data={"username": "nosuchuser", "password": "x" * 14, "csrf_token": _form_csrf(c)}).get_data(as_text=True)
    b = c.post("/login", data={"username": "admin", "password": "x" * 14, "csrf_token": _form_csrf(c)}).get_data(as_text=True)
    err = lambda h: re.findall(r'class="alert err" role="alert">([^<]*)<', h)
    assert err(a) and err(a) == err(b), (err(a), err(b))


def test_login_is_rate_limited_after_five_failures(web):
    c = web["app"].test_client()
    codes = []
    for _ in range(auth.MAX_FAILS + 1):
        codes.append(c.post("/login", data={"username": "viewer", "password": "bad-password-xx",
                                            "csrf_token": _form_csrf(c)}).status_code)
    assert codes[:auth.MAX_FAILS] == [401] * auth.MAX_FAILS
    assert codes[-1] == 429
    # even the CORRECT password is refused while the lock is in force
    r = c.post("/login", data={"username": "viewer", "password": PW, "csrf_token": _form_csrf(c)})
    assert r.status_code == 429


def test_session_cookie_is_httponly_strict_and_not_readable_by_js(web):
    c = web["app"].test_client()
    r = c.post("/login", data={"username": "admin", "password": PW, "csrf_token": _form_csrf(c)})
    cookie = [h for h in r.headers.getlist("Set-Cookie") if h.startswith("fu_session=")]
    assert cookie, r.headers.getlist("Set-Cookie")
    assert "HttpOnly" in cookie[0] and "SameSite=Strict" in cookie[0]


def test_logout_ends_the_session_server_side(web):
    app = web["app"]
    c = login_as(app, "admin")
    assert c.get("/api/v1/me").status_code == 200
    assert post(c, "/logout").status_code == 302
    assert c.get("/api/v1/me").status_code == 401
    assert c.get("/").status_code == 302


def test_idle_session_expires_server_side(web):
    app = web["app"]
    c = login_as(app, "viewer")
    con = conn(app)
    with db.tx(con):
        con.execute("UPDATE sessions SET last_seen_utc=?", (iso(utcnow() - timedelta(minutes=auth.IDLE_MINUTES + 5)),))
    con.close()
    assert c.get("/api/v1/me").status_code == 401


def test_absolute_session_expiry_is_enforced(web):
    app = web["app"]
    c = login_as(app, "viewer")
    con = conn(app)
    with db.tx(con):
        con.execute("UPDATE sessions SET expires_utc=?", (iso(utcnow() - timedelta(minutes=1)),))
    con.close()
    assert c.get("/api/v1/me").status_code == 401


# ---- CSRF -------------------------------------------------------------------------------------------------
def test_post_without_csrf_token_is_refused(web):
    r = web["admin"].post("/cases/1/note", data={"body": "hello"})
    assert r.status_code == 403
    assert count(web["app"], "SELECT COUNT(*) FROM case_notes") == 0


def test_post_with_wrong_csrf_token_is_refused(web):
    r = web["admin"].post("/cases/1/note", data={"body": "hello", "csrf_token": "wrong"})
    assert r.status_code == 403
    assert count(web["app"], "SELECT COUNT(*) FROM case_notes") == 0


def test_json_api_post_accepts_header_csrf_and_refuses_without_it(web):
    c = web["admin"]
    ok = jpost(c, "/simulation/customer-email", **{"from": "csrf@example.com", "mailbox": f"orders@{D}",
                                                  "subject": "CSRF header works", "body": "hello"})
    assert ok.status_code == 200 and ok.get_json()["ok"] is True
    bad = c.post("/simulation/customer-email", json={"subject": "no token"}, headers={"X-CSRF-Token": "nope"})
    assert bad.status_code == 403


# ---- role-based access control ----------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/", "/cases", "/cases/1", "/employees", "/review", "/audit", "/health", "/settings"])
def test_viewer_can_read_every_page(web, path):
    assert web["viewer"].get(path).status_code == 200


def test_viewer_is_forbidden_on_every_mutation(web):
    c = web["viewer"]
    cases = [post(c, "/cases/1/note", body="x"), post(c, "/cases/1/assign", employee_id="1"),
             post(c, "/cases/1/reopen"), post(c, "/cases/1/deadline", when="2026-12-20"),
             post(c, "/review/1/resolve", resolution="x"), post(c, "/users", username="a", password="b" * 14, role="Viewer"),
             post(c, "/users/1/active", active="0"), post(c, "/outbox/1/cancel")]
    assert [r.status_code for r in cases] == [403] * len(cases)
    assert c.get("/simulation").status_code == 403


def test_reviewer_may_assign_and_note_but_not_review_deadlines(web):
    c = web["reviewer"]
    assert post(c, "/cases/1/note", body="reviewer note").status_code == 302
    assert post(c, "/cases/1/assign", employee_id="2").status_code == 302
    assert post(c, "/cases/1/reopen").status_code == 403            # C13 CONFIRMED Admin only
    assert post(c, "/deadlines/1/decide", action="confirm", expected_version="1").status_code == 403   # C7 CONFIRMED
    assert c.get("/simulation").status_code == 403
    assert post(c, "/users", username="nope", password="z" * 14, role="Viewer").status_code == 403


def test_reviewer_assign_respects_the_configurable_switch(web, monkeypatch):
    monkeypatch.setattr(config.UNRESOLVED, "REVIEWER_CAN_ASSIGN", False)
    assert web["reviewer"].get("/cases").status_code == 200
    assert post(web["reviewer"], "/cases/1/assign", employee_id="2").status_code == 403


def test_denied_permission_is_audited(web):
    post(web["viewer"], "/cases/1/reopen")
    row = one(web["app"], "SELECT action, actor, detail FROM audit_log WHERE action='permission_denied' ORDER BY id DESC LIMIT 1")
    assert row is not None and row["actor"] == "viewer" and row["detail"] == "reopen_case"


def test_admin_can_do_everything_the_others_cannot(web):
    c = web["admin"]
    assert c.get("/simulation").status_code == 200
    assert post(c, "/cases/1/note", body="admin note").status_code == 302
    assert post(c, "/cases/1/reopen").status_code == 302


# ---- routing, input handling, injection ---------------------------------------------------------------
def test_missing_case_and_review_item_are_404(web):
    c = web["admin"]
    assert c.get("/cases/999999").status_code == 404
    assert c.post("/cases/999999/note", data={"body": "x", "csrf_token": c.csrf}).status_code == 404
    assert c.post("/review/999999/resolve", data={"resolution": "x", "csrf_token": c.csrf}).status_code == 404


def test_non_numeric_ids_do_not_reach_the_database(web):
    assert web["admin"].get("/cases/abc").status_code == 404


def test_sql_injection_in_search_parameters_is_harmless(web):
    app = web["app"]
    before = count(app, "SELECT COUNT(*) FROM cases")
    for q in ("' OR 1=1 --", "'; DROP TABLE cases; --", "%' UNION SELECT username,pw_hash FROM users --"):
        r = web["admin"].get("/cases", query_string={"q": q, "status": "' OR '1'='1", "sort": "id; DROP TABLE cases",
                                                     "dir": "asc", "page": "1"})
        assert r.status_code == 200
    assert count(app, "SELECT COUNT(*) FROM cases") == before
    assert count(app, "SELECT COUNT(*) FROM users") == 3


def test_malicious_subject_is_escaped_everywhere_it_appears(web):
    payload = "<script>alert(1)</script><img src=x onerror=alert(2)>"
    r = jpost(web["admin"], "/simulation/customer-email", **{"from": "xss@example.com", "mailbox": f"orders@{D}",
                                                            "subject": payload, "body": "body with <b>markup</b>"})
    assert r.get_json()["result"] == "case_created"
    case_id = r.get_json()["case_id"]
    for path in (f"/cases?q=alert", f"/cases/{case_id}"):
        html = web["admin"].get(path).get_data(as_text=True)
        assert "<script>alert(1)</script>" not in html, path
        assert "<img src=x onerror=alert(2)>" not in html, path
        assert "&lt;script&gt;" in html, path


def test_security_headers_are_present(web):
    r = web["admin"].get("/")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert r.headers["Cache-Control"] == "no-store"
    csp = r.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "'unsafe-inline'" not in csp


def test_oversized_request_is_refused(web):
    big = "a" * (300 * 1024)
    r = web["admin"].post("/cases/1/note", data={"body": big, "csrf_token": web["admin"].csrf})
    assert r.status_code == 413


def test_invalid_note_is_rejected_and_changes_nothing(web):
    app = web["app"]
    before = count(app, "SELECT COUNT(*) FROM case_notes")
    for body in ("", "   ", "x" * 2001):
        r = post(web["admin"], "/cases/1/note", body=body)
        assert r.status_code == 302 and "err=" in r.headers["Location"]
    assert count(app, "SELECT COUNT(*) FROM case_notes") == before


def test_invalid_deadline_date_is_rejected_and_changes_nothing(web):
    app = web["app"]
    before = count(app, "SELECT COUNT(*) FROM deadlines")
    r = post(web["admin"], "/cases/1/deadline", when="not-a-date", quote="by 15/12/2026")
    assert r.status_code == 302 and "err=" in r.headers["Location"]
    assert count(app, "SELECT COUNT(*) FROM deadlines") == before


def test_stale_expected_version_is_a_409_not_a_silent_overwrite(web):
    app = web["app"]
    r = jpost(web["admin"], "/cases/1/deadline", when="2026-12-20", quote="by 20/12/2026")
    did = r.get_json()["deadline_id"]
    stale = jpost(web["admin"], f"/deadlines/{did}/decide", action="confirm", expected_version=99)
    assert stale.status_code == 409
    assert one(app, "SELECT MAX(version) v FROM deadline_versions WHERE deadline_id=?", (did,))["v"] == 1
    ok = jpost(web["admin"], f"/deadlines/{did}/decide", action="confirm", expected_version=1)
    assert ok.status_code == 200 and ok.get_json()["version"] == 2


def test_rejected_deadline_needs_a_justification(web):
    app = web["app"]
    did = jpost(web["admin"], "/cases/1/deadline", when="2026-12-21", quote="by 21/12/2026").get_json()["deadline_id"]
    r = jpost(web["admin"], f"/deadlines/{did}/decide", action="reject", expected_version=1)
    assert r.status_code == 400 and "justification" in r.get_json()["error"]
    assert one(app, "SELECT MAX(version) v FROM deadline_versions WHERE deadline_id=?", (did,))["v"] == 1


def test_audit_log_is_read_only_through_the_web(web):
    app = web["app"]
    before = count(app, "SELECT COUNT(*) FROM audit_log")
    assert web["admin"].get("/audit").status_code == 200
    assert web["admin"].post("/audit", data={"csrf_token": web["admin"].csrf}).status_code == 405
    assert count(app, "SELECT COUNT(*) FROM audit_log") >= before
    assert count(app, "SELECT COUNT(*) FROM audit_log WHERE action='login_ok'") >= 1


# ---- user administration -----------------------------------------------------------------------------------
def test_last_active_admin_cannot_be_deactivated(web):
    app = web["app"]
    me = one(app, "SELECT id FROM users WHERE username='admin'")
    r = post(web["admin"], f"/users/{me['id']}/active", active="0")
    assert r.status_code == 302 and "err=" in r.headers["Location"]
    assert one(app, "SELECT active FROM users WHERE username='admin'")["active"] == 1
    assert count(app, "SELECT COUNT(*) FROM users WHERE role='Admin' AND active=1") == 1


def test_created_user_can_log_in_and_deactivation_kills_their_sessions(web):
    app = web["app"]
    assert post(web["admin"], "/users", username="newreviewer", password="another-password-1", role="Reviewer").status_code == 302
    other = login_as(app, "newreviewer", "another-password-1")
    assert other.get("/api/v1/me").status_code == 200
    uid = one(app, "SELECT id FROM users WHERE username='newreviewer'")["id"]
    assert post(web["admin"], f"/users/{uid}/active", active="0").status_code == 302
    assert other.get("/api/v1/me").status_code == 401
    assert count(app, "SELECT COUNT(*) FROM sessions WHERE user_id=?", (uid,)) == 0


def test_user_creation_validates_role_and_password(web):
    app = web["app"]
    assert post(web["admin"], "/users", username="shortpw", password="short", role="Viewer").status_code == 302
    assert count(app, "SELECT COUNT(*) FROM users WHERE username='shortpw'") == 0
    assert post(web["admin"], "/users", username="weirdrole", password="a-long-password-1", role="Owner").status_code == 302
    assert count(app, "SELECT COUNT(*) FROM users WHERE username='weirdrole'") == 0
    assert post(web["admin"], "/users", username="admin", password="a-long-password-1", role="Admin").status_code == 302
    assert count(app, "SELECT COUNT(*) FROM users WHERE username='admin'") == 1


# ---- end-to-end journey ------------------------------------------------------------------------------------
def test_full_journey_from_customer_email_to_audited_resolution(web):
    app = web["app"]
    c = web["admin"]

    # 1. a synthetic customer email arrives (same code path real intake would use)
    r = jpost(c, "/simulation/customer-email", **{"from": "journey@example.com", "mailbox": f"orders@{D}",
                                                  "subject": "Journey order 5150 is late", "body": "Where is order 5150?"}).get_json()
    assert r["result"] == "case_created"
    cid = r["case_id"]
    assert c.get(f"/api/v1/cases/{cid}").get_json()["case"]["status"] == "NOT_REPLIED"

    # 2. assign it, then run the scheduler far enough ahead that the 48h timer is due
    emp = one(app, "SELECT id FROM employees WHERE email=?", (f"omar@{D}",))["id"]
    assert jpost(c, f"/cases/{cid}/assign", employee_id=emp).status_code == 200
    tick = jpost(c, "/simulation/tick", hours_ahead=200).get_json()
    assert tick["simulated_created"] >= 1
    ob = one(app, "SELECT * FROM outbox WHERE case_id=? ORDER BY id DESC LIMIT 1", (cid,))
    assert ob is not None and ob["state"] == "simulated"

    # 3. synthetic reconciliation says the reminder was found after 2 minutes
    sc = jpost(c, "/simulation/scenario", outbox_id=ob["id"], scenario="found_at_2").get_json()
    assert sc["final_state"] == "sent_confirmed"

    # 4. the employee answers with a valid REF and an accepted status keyword
    rep = jpost(c, "/simulation/reply", case_id=cid, ref="valid", sender="assigned", keyword="REPLIED", hours_ahead=200).get_json()
    assert rep["result"] == "reply_accepted", rep
    assert c.get(f"/api/v1/cases/{cid}").get_json()["case"]["status"] == "REPLIED"

    # 5. the REF is single-use: replaying it is rejected and the case does not move
    again = jpost(c, "/simulation/reply", case_id=cid, ref="valid", sender="assigned", keyword="RESOLVED", hours_ahead=200).get_json()
    assert again["result"] == "reply_rejected" and again["reason"] == "ref_used"
    assert c.get(f"/api/v1/cases/{cid}").get_json()["case"]["status"] == "REPLIED"

    # 6. a deadline is proposed by a Reviewer and decided by the Admin (C7)
    did = jpost(web["reviewer"], f"/cases/{cid}/deadline", when="2026-12-24", quote="by 24/12/2026").get_json()["deadline_id"]
    assert jpost(web["reviewer"], f"/deadlines/{did}/decide", action="confirm", expected_version=1).status_code == 403
    dec = jpost(c, f"/deadlines/{did}/decide", action="confirm", expected_version=1).get_json()
    assert dec["version"] == 2

    # 7. a second cycle: new reminder, new REF, employee reports RESOLVED
    jpost(c, "/simulation/tick", hours_ahead=400)
    ob2 = one(app, "SELECT * FROM outbox WHERE case_id=? ORDER BY id DESC LIMIT 1", (cid,))
    jpost(c, "/simulation/scenario", outbox_id=ob2["id"], scenario="found_at_2")
    res = jpost(c, "/simulation/reply", case_id=cid, ref="valid", sender="assigned", keyword="RESOLVED", hours_ahead=400).get_json()
    assert res["result"] == "reply_accepted", res
    assert c.get(f"/api/v1/cases/{cid}").get_json()["case"]["status"] == "RESOLVED"

    # 8. the Admin reopens the SAME case id (C13); status goes back to NOT_REPLIED
    assert jpost(c, f"/cases/{cid}/reopen").status_code == 200
    assert c.get(f"/api/v1/cases/{cid}").get_json()["case"]["status"] == "NOT_REPLIED"

    # 9. the whole story is on the audit page and in the case timeline
    audit_html = c.get("/audit").get_data(as_text=True)
    assert "case_reopened" in audit_html or "reopen" in audit_html.lower()
    detail = c.get(f"/api/v1/cases/{cid}").get_json()
    kinds = [e["kind"] for e in detail["events"]]
    for expected in ("case_created", "assigned", "reply_accepted", "deadline_confirm", "reopened"):
        assert expected in kinds, (expected, kinds)
    assert detail["case"]["status"] == "NOT_REPLIED"
    assert c.get("/health").status_code == 200


def test_second_customer_email_on_a_resolved_case_waits_for_the_admin(web):
    app = web["app"]
    c = web["admin"]
    r = jpost(c, "/simulation/customer-email", **{"from": "late@example.com", "mailbox": f"orders@{D}",
                                                  "subject": "Resolved then reopened by mail", "body": "one"}).get_json()
    cid = r["case_id"]
    emp = one(app, "SELECT id FROM employees WHERE email=?", (f"omar@{D}",))["id"]
    jpost(c, f"/cases/{cid}/assign", employee_id=emp)
    jpost(c, "/simulation/tick", hours_ahead=200)
    ob = one(app, "SELECT * FROM outbox WHERE case_id=? ORDER BY id DESC LIMIT 1", (cid,))
    jpost(c, "/simulation/scenario", outbox_id=ob["id"], scenario="found_at_2")
    assert jpost(c, "/simulation/reply", case_id=cid, ref="valid", sender="assigned", keyword="RESOLVED").get_json()["result"] == "reply_accepted"
    # a new customer email on the resolved case must not silently reopen it
    out = jpost(c, "/simulation/customer-email", **{"from": "late@example.com", "mailbox": f"orders@{D}",
                                                    "subject": "Still waiting", "body": "two"}).get_json()
    assert out["case_id"] != cid or out["result"] in ("review_item_created", "case_resolved_review")
    assert c.get(f"/api/v1/cases/{cid}").get_json()["case"]["status"] == "RESOLVED"
