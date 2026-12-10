"""Regression tests for the pre-deployment hardening pass: Simulation Lab switch, dry-run retention in the lab,
AI results and case subjects expiring with email content, Case ID linking, single-sender rule, user-list access,
and bad input answered with 400 instead of 500."""
import json
from datetime import timedelta

import pytest

from app import db, intake, retention, seed, synthetic
from app.db import iso, utcnow
from app.web import create_app

from .conftest import PW, login

D = synthetic.COMPANY_DOMAIN


def jpost(c, url, **data):
    return c.post(url, json=data, headers={"X-CSRF-Token": c.csrf})


def customer(con, subject="Need help", body="please help", frm="cust@example.com", **kw):
    return synthetic.deliver_customer_email(con, frm, f"orders@{D}", subject, body, **kw)


# ---- Simulation Lab switch ------------------------------------------------------------------------
def test_simulation_lab_is_off_unless_asked_for(dbpath, monkeypatch):
    monkeypatch.delenv("FU_SIMULATION_LAB", raising=False)
    c = db.connect(dbpath)
    seed.seed(c, PW)
    c.close()
    app = create_app(dbpath, testing=True)
    admin = login(app, "admin")
    assert admin.get("/simulation").status_code == 404
    assert jpost(admin, "/simulation/tick", hours_ahead=1).status_code == 404
    assert jpost(admin, "/simulation/customer-email", subject="x").status_code == 404
    assert "Simulation lab" not in admin.get("/").get_data(as_text=True)


def test_simulation_lab_env_switch(dbpath, monkeypatch):
    monkeypatch.setenv("FU_SIMULATION_LAB", "1")
    assert create_app(dbpath, testing=True).config["SIMULATION_LAB"] is True
    monkeypatch.setenv("FU_SIMULATION_LAB", "0")
    assert create_app(dbpath, testing=True).config["SIMULATION_LAB"] is False


# ---- retention from the lab is a dry run ------------------------------------------------------------
def test_lab_retention_is_a_dry_run(web, dbpath):
    admin = web["admin"]
    c = db.connect(dbpath)
    sessions_before = c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    rows_before = c.execute("SELECT COUNT(*) FROM excluded_metadata").fetchone()[0] + c.execute("SELECT COUNT(*) FROM job_runs").fetchone()[0]
    r = jpost(admin, "/simulation/retention", days_ahead=400)
    assert r.status_code == 200 and r.get_json()["dry_run"] is True
    assert r.get_json()["expired_sessions_deleted"] >= 1            # it reports what WOULD go ...
    assert c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == sessions_before   # ... but nothing went
    assert c.execute("SELECT COUNT(*) FROM excluded_metadata").fetchone()[0] + c.execute("SELECT COUNT(*) FROM job_runs").fetchone()[0] == rows_before
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE action='retention_dry_run'").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM audit_log WHERE action='retention_run'").fetchone()[0] == 0
    c.close()
    assert admin.get("/").status_code == 200                       # the admin is still logged in


def test_retention_dry_run_changes_no_content(seeded):
    customer(seeded, "Old", "old body", message_id="dry1@x")
    seeded.execute("UPDATE cases SET status='RESOLVED'")
    out = retention.run(seeded, utcnow() + timedelta(days=400), dry_run=True)
    assert out["customer_email_content_purged"] >= 1
    assert seeded.execute("SELECT content_purged, body FROM emails WHERE message_id='dry1@x'").fetchone()[1] == "old body\n"
    assert not seeded.in_transaction


# ---- AI results and case subjects expire with the content --------------------------------------
def _fake_analysis(con, case_id, created, text="quoted customer sentence"):
    con.execute("INSERT INTO email_understanding(case_id,created_utc,created_by,provider,model,processing_version,status,result_json) "
                "VALUES (?,?,?,?,?,?,?,?)", (case_id, iso(created), "t", "p", "m", "v", "ok", json.dumps({"evidence": text})))


def test_retention_purges_ai_quotes_and_case_subject(seeded):
    r = customer(seeded, "Secret subject", "old body", message_id="ai1@x")
    cid = r["case_id"]
    _fake_analysis(seeded, cid, utcnow())
    seeded.execute("UPDATE cases SET status='RESOLVED' WHERE id=?", (cid,))
    keep = customer(seeded, "Fresh subject", "fresh body", message_id="ai2@x")["case_id"]
    _fake_analysis(seeded, keep, utcnow() + timedelta(days=399))   # recent analysis of a case whose content is kept
    seeded.execute("UPDATE emails SET received_utc=? WHERE message_id='ai2@x'", (iso(utcnow() + timedelta(days=399)),))
    out = retention.run(seeded, utcnow() + timedelta(days=400))
    assert out["ai_results_purged"] == 1 and out["case_subjects_purged"] >= 1
    row = seeded.execute("SELECT status, result_json, error FROM email_understanding WHERE case_id=?", (cid,)).fetchone()
    assert (row["status"], row["result_json"], row["error"]) == ("skipped", None, "content_purged_by_retention")
    assert seeded.execute("SELECT COUNT(*) FROM email_understanding WHERE case_id=?", (cid,)).fetchone()[0] == 1   # row kept
    assert seeded.execute("SELECT subject FROM cases WHERE id=?", (cid,)).fetchone()[0] == retention.PURGED_SUBJECT
    assert seeded.execute("SELECT result_json FROM email_understanding WHERE case_id=?", (keep,)).fetchone()[0] is not None
    assert seeded.execute("SELECT subject FROM cases WHERE id=?", (keep,)).fetchone()[0] == "Fresh subject"


def test_old_ai_analysis_on_held_open_case_is_purged(seeded):
    cid = customer(seeded, "Open case", "body", message_id="ai3@x")["case_id"]
    _fake_analysis(seeded, cid, utcnow())
    out = retention.run(seeded, utcnow() + timedelta(days=400))
    assert out["open_case_content_held_u2"] >= 1                  # the email itself is held (U2 default)
    assert seeded.execute("SELECT result_json FROM email_understanding WHERE case_id=?", (cid,)).fetchone()[0] is None


# ---- Case ID in the subject -----------------------------------------------------------------------
def test_case_id_from_a_stranger_does_not_link(seeded):
    first = customer(seeded, "My order", "hello", frm="owner@example.com")
    code = seeded.execute("SELECT case_code FROM cases WHERE id=?", (first["case_id"],)).fetchone()[0]
    out = customer(seeded, f"About {code}", "injected", frm="stranger@evil.example")
    assert out["result"] == "case_created" and out["case_id"] != first["case_id"]
    items = seeded.execute("SELECT detail FROM review_items WHERE case_id=? AND kind='possible_related_case'", (out["case_id"],)).fetchall()
    assert any(code in i[0] for i in items)
    assert seeded.execute("SELECT COUNT(*) FROM case_emails WHERE case_id=?", (first["case_id"],)).fetchone()[0] == 1


def test_case_id_from_the_same_sender_still_links(seeded):
    first = customer(seeded, "My order", "hello", frm="owner@example.com")
    code = seeded.execute("SELECT case_code FROM cases WHERE id=?", (first["case_id"],)).fetchone()[0]
    out = customer(seeded, f"Re: {code} any news?", "still waiting", frm="Owner@Example.com")
    assert out == {**out, "result": "linked_to_case", "case_id": first["case_id"]}


# ---- exactly one sender -------------------------------------------------------------------------
@pytest.mark.parametrize("frm", [f"zed@evil.example, omar@{D}", f"omar@{D}, zed@evil.example"])
def test_several_from_addresses_are_not_stored(seeded, frm):
    raw = f"From: {frm}\r\nTo: x@{D}\r\nSubject: Re: [C-000001] [REF:AAAAAAAAAAAAAAAA]\r\nMessage-ID: <multi@x>\r\n\r\nRESOLVED\r\n".encode()
    out = intake.ingest(seeded, f"multi:{frm}", raw)
    assert out == {"result": "excluded", "category": "invalid_sender"}
    assert seeded.execute("SELECT COUNT(*) FROM replies WHERE message_id='multi@x'").fetchone()[0] == 0
    assert seeded.execute("SELECT COUNT(*) FROM emails WHERE message_id='multi@x'").fetchone()[0] == 0


def test_missing_from_is_not_stored(seeded):
    out = intake.ingest(seeded, "nofrom", b"To: x@example.com\r\nSubject: hi\r\nMessage-ID: <nofrom@x>\r\n\r\nbody\r\n")
    assert out["category"] == "invalid_sender"


# ---- user list is Admin only -----------------------------------------------------------------------
@pytest.mark.parametrize("role", ["viewer", "reviewer"])
def test_user_list_hidden_from_non_admins(web, role):
    page = web[role].get("/settings").get_data(as_text=True)
    assert "visible to Admins only" in page and ">admin<" not in page


def test_user_list_shown_to_admin(web):
    page = web["admin"].get("/settings").get_data(as_text=True)
    assert ">admin<" in page and ">viewer<" in page


# ---- bad input is a 400, not a 500 ---------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/cases?page=abc", "/audit?page=abc", "/api/v1/cases?page=abc"])
def test_bad_page_number_falls_back_to_page_one(web, path):
    assert web["viewer"].get(path).status_code == 200


@pytest.mark.parametrize("url,data", [
    ("/simulation/tick", {"hours_ahead": "abc"}),
    ("/simulation/tick", {"hours_ahead": "nan"}),
    ("/simulation/tick", {"hours_ahead": "inf"}),
    ("/simulation/retention", {"days_ahead": "inf"}),
    ("/simulation/retention", {"days_ahead": "-5"}),
    ("/simulation/reply", {"case_id": 1, "sender": "99999"}),
    ("/simulation/reply", {"case_id": 1, "sender": "outsider", "hours_ahead": "abc"}),
])
def test_bad_simulation_input_is_400(web, url, data):
    r = jpost(web["admin"], url, **data)
    assert r.status_code == 400, r.get_data(as_text=True)[:200]
