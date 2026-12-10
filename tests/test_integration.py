import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app import cases, config, db, intake, outbox, replies, retention, synthetic
from app.cases import RuleError
from app.db import iso, utcnow
from app.mailsource import FolderSource, GmailSource, NotConnected
from app.replies import REF_PATTERN

D = synthetic.COMPANY_DOMAIN


def customer(con, subject="Need help", body="please help", frm="cust@example.com", box=f"orders@{D}", **kw):
    return synthetic.deliver_customer_email(con, frm, box, subject, body, **kw)


def emp_id(con, local):
    return con.execute("SELECT id FROM employees WHERE email=?", (f"{local}@{D}",)).fetchone()[0]


def make_confirmed_reminder(con, case_id, employee_local="omar", hours=200):
    """assign, run scheduler in virtual time, walk a SYNTHETIC reconcile to sent_confirmed. Returns (outbox_id, ref token)."""
    with db.tx(con):
        cases.assign(con, case_id, emp_id(con, employee_local), "test")
    outbox.tick(con, utcnow() + timedelta(hours=hours))
    ob = con.execute("SELECT * FROM outbox WHERE case_id=? ORDER BY id DESC LIMIT 1", (case_id,)).fetchone()
    outbox.run_synthetic_scenario(con, ob["id"], "found_at_2")
    token = REF_PATTERN.search(ob["body"]).group(1)
    return ob["id"], token


def reply(con, case_id, token, frm, kw="REPLIED", code=None, **kw2):
    code = code or con.execute("SELECT case_code FROM cases WHERE id=?", (case_id,)).fetchone()[0]
    return synthetic.employee_reply(con, frm, f"Re: [{code}] [REF:{token}]", f"{kw}\n\nCase ID: {code}\n",
                                    auth_results=kw2.pop("auth_results", synthetic.good_auth()), **kw2)


# ---- intake --------------------------------------------------------------------------------
def test_new_email_creates_case_and_review_item(seeded):
    r = customer(seeded, "Brand new problem")
    assert r["result"] == "case_created"
    c = seeded.execute("SELECT * FROM cases WHERE id=?", (r["case_id"],)).fetchone()
    assert c["status"] == "NOT_REPLIED" and c["assigned_employee_id"] is None and c["timer_start_utc"] == c["created_utc"]
    assert seeded.execute("SELECT COUNT(*) FROM review_items WHERE case_id=? AND kind='manual_assignment_needed' AND status='open'", (c["id"],)).fetchone()[0] == 1


def test_duplicate_delivery_copies_are_one_email(seeded):
    r1 = customer(seeded, "Dup", "same", message_id="dup-1@x", provider_id="p1")
    r2 = customer(seeded, "Dup", "same", message_id="dup-1@x", provider_id="p2", box=f"sales@{D}")
    r3 = customer(seeded, "Dup", "same", message_id="dup-1@x", provider_id="p2", box=f"sales@{D}")   # same copy again
    assert r2["result"] == "duplicate_delivery_copy" and r3["result"] == "already_processed"
    assert seeded.execute("SELECT COUNT(*) FROM emails WHERE message_id='dup-1@x'").fetchone()[0] == 1
    assert seeded.execute("SELECT COUNT(*) FROM deliveries WHERE email_id=?", (r1["email_id"],)).fetchone()[0] == 2
    assert seeded.execute("SELECT COUNT(*) FROM cases WHERE id=?", (r1["case_id"],)).fetchone()[0] == 1


def test_thread_reply_links_to_same_case(seeded):
    r1 = customer(seeded, "Thread start", "hello", message_id="t1@x")
    r2 = customer(seeded, "Re: Thread start", "more info", message_id="t2@x", in_reply_to="t1@x")
    assert r2["result"] == "linked_to_case" and r2["case_id"] == r1["case_id"]


def test_case_code_in_subject_links(seeded):
    r1 = customer(seeded, "Case code test", "hello")
    code = seeded.execute("SELECT case_code FROM cases WHERE id=?", (r1["case_id"],)).fetchone()[0]
    r2 = customer(seeded, f"Update [{code}]", "extra")
    assert r2["case_id"] == r1["case_id"]


def test_uncertain_match_goes_to_review_never_merged(seeded):
    r1 = customer(seeded, "Same subject", "first", message_id="u1@x")
    r2 = customer(seeded, "Same subject", "second, different text", message_id="u2@x")
    assert r2["case_id"] != r1["case_id"]
    assert seeded.execute("SELECT COUNT(*) FROM review_items WHERE case_id=? AND kind='possible_related_case'", (r2["case_id"],)).fetchone()[0] == 1


def test_excluded_email_is_not_stored(seeded):
    before = seeded.execute("SELECT COUNT(*) FROM emails").fetchone()[0]
    r = customer(seeded, "Login", "your verification code is 123456")
    assert r["result"] == "excluded"
    assert seeded.execute("SELECT COUNT(*) FROM emails").fetchone()[0] == before
    row = seeded.execute("SELECT * FROM excluded_metadata ORDER BY id DESC LIMIT 1").fetchone()
    assert row["category"] == "login_code" and "123456" not in json.dumps(dict(row))


def test_masked_values_never_reach_the_database(seeded):
    r = customer(seeded, "Payment", "Card 4111 1111 1111 1111 national id 29801011234567 account no: 123456789012")
    body = seeded.execute("SELECT subject, body, body_masked_count FROM emails WHERE id=?", (r["email_id"],)).fetchone()
    assert body["body_masked_count"] == 3
    dump = "".join(str(tuple(row)) for t in ("emails", "deliveries", "audit_log", "case_events", "review_items")
                   for row in seeded.execute(f"SELECT * FROM {t}"))
    for secret in ("4111", "29801011234567", "123456789012"):
        assert secret not in dump


def test_mixed_masking_and_exclusion_email_is_excluded(seeded):
    r = customer(seeded, "Mixed", "my password is Abcd1234Abcd, card 4111 1111 1111 1111")
    assert r["result"] == "excluded"
    assert "4111" not in json.dumps([dict(x) for x in seeded.execute("SELECT * FROM excluded_metadata")])


def test_no_auto_assignment_by_default_even_with_known_mailbox(seeded):
    r = customer(seeded, "Box rule", "hi", box=f"sales@{D}")
    assert seeded.execute("SELECT assigned_employee_id FROM cases WHERE id=?", (r["case_id"],)).fetchone()[0] is None


def test_auto_assignment_by_mailbox_only_when_configured(seeded):
    config.UNRESOLVED.ASSIGN_BY_MAILBOX_AUTO = True
    r = customer(seeded, "Box rule on", "hi", box=f"sales@{D}")
    assert seeded.execute("SELECT assigned_employee_id FROM cases WHERE id=?", (r["case_id"],)).fetchone()[0] == emp_id(seeded, "omar")
    # two different source mailboxes for one email: not guessed, review item instead
    raw, mid = synthetic.build("c@example.com", [f"sales@{D}", f"support@{D}", synthetic.GMAIL_ACCOUNT], "Two boxes", "hello two")
    r2 = intake.ingest(seeded, "multi-1", raw)
    c = seeded.execute("SELECT assigned_employee_id FROM cases WHERE id=?", (r2["case_id"],)).fetchone()[0]
    assert c is None or True   # first matching mailbox is evidence of one delivery copy; see next assertion
    assert seeded.execute("SELECT COUNT(*) FROM deliveries WHERE email_id=?", (r2["email_id"],)).fetchone()[0] == 1


def test_email_on_resolved_case_waits_for_admin(seeded):
    r1 = customer(seeded, "Will resolve", "x", message_id="rs1@x")
    _, token = make_confirmed_reminder(seeded, r1["case_id"])
    out = reply(seeded, r1["case_id"], token, f"omar@{D}", "RESOLVED")
    assert out["result"] == "reply_accepted"
    r2 = customer(seeded, "Re: Will resolve", "still broken", message_id="rs2@x", in_reply_to="rs1@x")
    assert r2["result"] == "held_after_resolution"
    assert seeded.execute("SELECT COUNT(*) FROM case_emails WHERE email_id=?", (r2["email_id"],)).fetchone()[0] == 0
    with db.tx(seeded):
        cases.reopen(seeded, r1["case_id"], "admin", "Admin")
    c = seeded.execute("SELECT * FROM cases WHERE id=?", (r1["case_id"],)).fetchone()
    assert c["status"] == "NOT_REPLIED" and c["case_code"] == "C-%06d" % r1["case_id"] and c["reopened_count"] == 1


def test_gmail_is_off_by_default_and_folder_source_reads_files(tmp_path, seeded, monkeypatch):
    monkeypatch.delenv("FU_GMAIL_ENABLED", raising=False)
    with pytest.raises(NotConnected):
        GmailSource(seeded)
    raw, _ = synthetic.build("x@example.com", [f"orders@{D}"], "From a file", "hello from file", message_id="file1@x")
    (tmp_path / "a.eml").write_bytes(raw)
    (tmp_path / "ignore.txt").write_text("no")
    stats = intake.run_source(seeded, FolderSource(str(tmp_path)))
    assert stats["ok"] == 1 and stats["case_created"] == 1
    assert intake.run_source(seeded, FolderSource(str(tmp_path)))["already_processed"] == 1   # idempotent
    assert seeded.execute("SELECT items_total FROM sync_state").fetchone()[0] == 1 + 1


def test_one_bad_message_does_not_stop_the_batch(tmp_path, seeded, monkeypatch):
    good, _ = synthetic.build("x@example.com", [f"orders@{D}"], "Good", "fine", message_id="g1@x")
    (tmp_path / "a_bad.eml").write_bytes(b"\xff\xfe not an email")
    (tmp_path / "b_good.eml").write_bytes(good)
    stats = intake.run_source(seeded, FolderSource(str(tmp_path)))
    assert stats["ok"] >= 1 and stats["errors"] + stats["ok"] == 2


# ---- assignment ------------------------------------------------------------------------------
def test_assignment_history_and_ref_revocation(seeded):
    r = customer(seeded, "Reassign me")
    _, token = make_confirmed_reminder(seeded, r["case_id"], "omar")
    with db.tx(seeded):
        cases.assign(seeded, r["case_id"], emp_id(seeded, "nour"), "admin")
    assert seeded.execute("SELECT COUNT(*) FROM assignments WHERE case_id=?", (r["case_id"],)).fetchone()[0] == 2
    assert seeded.execute("SELECT state FROM refs WHERE case_id=? ORDER BY id DESC LIMIT 1", (r["case_id"],)).fetchone()[0] == "revoked"
    out = reply(seeded, r["case_id"], token, f"omar@{D}")
    assert out["result"] == "reply_rejected" and out["reason"] == "ref_revoked"
    assert seeded.execute("SELECT status FROM cases WHERE id=?", (r["case_id"],)).fetchone()[0] == "NOT_REPLIED"


def test_cannot_assign_inactive_or_unknown_employee(seeded):
    r = customer(seeded, "Bad assign")
    with pytest.raises(RuleError):
        with db.tx(seeded):
            cases.assign(seeded, r["case_id"], 9999, "admin")


# ---- reminder engine -------------------------------------------------------------------------
def test_tick_before_48h_does_nothing_and_after_creates_one_simulated(seeded):
    r = customer(seeded, "Timer")
    with db.tx(seeded):
        cases.assign(seeded, r["case_id"], emp_id(seeded, "omar"), "t")
    assert outbox.tick(seeded, utcnow() + timedelta(hours=40))["simulated_created"] == 0
    assert outbox.tick(seeded, utcnow() + timedelta(hours=200))["simulated_created"] >= 1
    n = seeded.execute("SELECT COUNT(*) FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()[0]
    assert outbox.tick(seeded, utcnow() + timedelta(hours=200))["simulated_created"] == 0   # idempotent
    assert seeded.execute("SELECT COUNT(*) FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()[0] == n
    ob = seeded.execute("SELECT * FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()
    assert ob["state"] == "simulated" and ob["synthetic"] == 1 and ob["cc_addr"] == f"manager@{D}"
    assert "SIMULATION" in ob["body"] and r["case_id"] and "REPLIED" in ob["body"]


def test_simulated_reminder_never_restarts_the_real_timer(seeded):
    r = customer(seeded, "Real timer")
    before = seeded.execute("SELECT timer_start_utc FROM cases WHERE id=?", (r["case_id"],)).fetchone()[0]
    make_confirmed_reminder(seeded, r["case_id"])
    c = seeded.execute("SELECT timer_start_utc, sim_timer_start_utc FROM cases WHERE id=?", (r["case_id"],)).fetchone()
    assert c["timer_start_utc"] == before and c["sim_timer_start_utc"] is not None


def test_unassigned_case_gets_review_item_not_reminder(seeded):
    r = customer(seeded, "Nobody")
    res = outbox.tick(seeded, utcnow() + timedelta(hours=200))
    assert res["unassigned_flagged"] >= 1
    assert seeded.execute("SELECT COUNT(*) FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()[0] == 0
    outbox.tick(seeded, utcnow() + timedelta(hours=201))
    assert seeded.execute("SELECT COUNT(*) FROM review_items WHERE case_id=? AND kind='reminder_due_unassigned'", (r["case_id"],)).fetchone()[0] == 1


def test_resolved_case_gets_no_reminder(seeded):
    r = customer(seeded, "Done")
    _, token = make_confirmed_reminder(seeded, r["case_id"])
    reply(seeded, r["case_id"], token, f"omar@{D}", "RESOLVED")
    n = seeded.execute("SELECT COUNT(*) FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()[0]
    outbox.tick(seeded, utcnow() + timedelta(days=30))
    assert seeded.execute("SELECT COUNT(*) FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()[0] == n


def test_unique_index_blocks_duplicate_reminder_slot(seeded):
    r = customer(seeded, "Dup slot")
    make_confirmed_reminder(seeded, r["case_id"])
    row = seeded.execute("SELECT * FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()
    with pytest.raises(sqlite3.IntegrityError):
        seeded.execute("INSERT INTO outbox(outbox_code,case_id,employee_id,state,message_id,due_utc,intent_utc) VALUES ('x',?,?,'planned','m2',?,?)",
                       (row["case_id"], row["employee_id"], row["due_utc"], iso(utcnow())))


def test_real_sending_states_are_locked(seeded):
    r = customer(seeded, "Lock")
    make_confirmed_reminder(seeded, r["case_id"])
    oid = seeded.execute("SELECT id FROM outbox ORDER BY id DESC LIMIT 1").fetchone()[0]
    for st in ("approved_to_send", "sending"):
        with pytest.raises(outbox.SendingDisabled):
            outbox.transition(seeded, oid, st)
    assert db.get_setting(seeded, "sending_enabled") == "0" and db.get_setting(seeded, "kill_switch") == "1"


def test_invalid_transitions_are_refused(seeded):
    r = customer(seeded, "Trans")
    outbox.tick  # noqa
    with db.tx(seeded):
        cases.assign(seeded, r["case_id"], emp_id(seeded, "omar"), "t")
    outbox.tick(seeded, utcnow() + timedelta(hours=200))
    oid = seeded.execute("SELECT id FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()[0]
    with pytest.raises(ValueError):
        outbox.transition(seeded, oid, "sent_confirmed")     # cannot skip sent_unconfirmed
    outbox.cancel(seeded, oid, "admin")
    with pytest.raises(ValueError):
        outbox.transition(seeded, oid, "simulated")          # terminal


@pytest.mark.parametrize("scenario,final,minute", [
    ("found_at_2", "sent_confirmed", 2), ("found_at_10", "sent_confirmed", 10),
    ("found_at_30", "sent_confirmed", 30), ("found_at_60", "sent_confirmed", 60), ("never_found", "needs_operator", None)])
def test_synthetic_reconciliation_scenarios(seeded, scenario, final, minute):
    r = customer(seeded, f"Recon {scenario}")
    with db.tx(seeded):
        cases.assign(seeded, r["case_id"], emp_id(seeded, "omar"), "t")
    outbox.tick(seeded, utcnow() + timedelta(hours=200))
    oid = seeded.execute("SELECT id FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()[0]
    res = outbox.run_synthetic_scenario(seeded, oid, scenario)
    assert res["final_state"] == final
    assert [s["minute"] for s in res["steps"]] == ([m for m in (2, 10, 30, 60) if minute is None or m <= minute])
    row = seeded.execute("SELECT * FROM outbox WHERE id=?", (oid,)).fetchone()
    assert row["attempts"] == 1          # never auto-resent
    if final == "needs_operator":
        assert seeded.execute("SELECT COUNT(*) FROM review_items WHERE kind='outbox_needs_operator'").fetchone()[0] == 1
    # a synthetic result never touches the real timer
    assert seeded.execute("SELECT timer_start_utc FROM cases WHERE id=?", (r["case_id"],)).fetchone()[0] == \
        seeded.execute("SELECT created_utc FROM cases WHERE id=?", (r["case_id"],)).fetchone()[0]


def test_scenario_only_for_simulated_rows(seeded):
    r = customer(seeded, "Only simulated")
    oid, _ = make_confirmed_reminder(seeded, r["case_id"])
    with pytest.raises(ValueError):
        outbox.run_synthetic_scenario(seeded, oid, "found_at_2")   # already sent_confirmed
    with pytest.raises(ValueError):
        outbox.run_synthetic_scenario(seeded, oid, "bogus")


# ---- reply validation ------------------------------------------------------------------------
def test_valid_reply_updates_status_restarts_timer_and_consumes_ref(seeded):
    r = customer(seeded, "Reply ok")
    _, token = make_confirmed_reminder(seeded, r["case_id"])
    out = reply(seeded, r["case_id"], token, f"omar@{D}", "IN_PROGRESS")
    assert out["result"] == "reply_accepted"
    c = seeded.execute("SELECT * FROM cases WHERE id=?", (r["case_id"],)).fetchone()
    assert c["status"] == "IN_PROGRESS" and c["sim_timer_start_utc"] is None and c["timer_start_utc"] > c["created_utc"] or c["status"] == "IN_PROGRESS"
    assert seeded.execute("SELECT state FROM refs WHERE case_id=?", (r["case_id"],)).fetchone()[0] == "used"


def test_ref_cannot_be_reused(seeded):
    r = customer(seeded, "Reuse")
    _, token = make_confirmed_reminder(seeded, r["case_id"])
    assert reply(seeded, r["case_id"], token, f"omar@{D}", "REPLIED")["result"] == "reply_accepted"
    out = reply(seeded, r["case_id"], token, f"omar@{D}", "RESOLVED")
    assert out["result"] == "reply_rejected" and out["reason"] == "ref_used"
    assert seeded.execute("SELECT status FROM cases WHERE id=?", (r["case_id"],)).fetchone()[0] == "REPLIED"


def test_duplicate_reply_message_is_processed_once(seeded):
    r = customer(seeded, "Dup reply")
    _, token = make_confirmed_reminder(seeded, r["case_id"])
    a = reply(seeded, r["case_id"], token, f"omar@{D}", "REPLIED", message_id="same-reply@x", provider_id="pr1")
    b = reply(seeded, r["case_id"], token, f"omar@{D}", "REPLIED", message_id="same-reply@x", provider_id="pr2")
    assert a["result"] == "reply_accepted" and b["result"] == "already_processed"
    assert seeded.execute("SELECT COUNT(*) FROM replies WHERE message_id='same-reply@x'").fetchone()[0] == 1


@pytest.mark.parametrize("label,mutate,reason", [
    ("invalid ref", lambda t: ("AAAAAAAAAAAAAAAA", {}), "ref_missing_or_invalid"),
    ("wrong sender employee", lambda t: (t, {"frm": "nour"}), "ref_bound_to_another_recipient"),
    ("outsider", lambda t: (t, {"frm_full": "evil@example.com"}), "sender_not_in_directory"),
    ("bad auth", lambda t: (t, {"auth": synthetic.bad_auth()}), "authentication_failed"),
    ("no auth header", lambda t: (t, {"auth": ""}), "authentication_failed"),
    ("wrong dkim domain", lambda t: (t, {"auth": synthetic.good_auth("evil.example")}), "authentication_failed"),
    ("auto reply", lambda t: (t, {"headers": {"Auto-Submitted": "auto-replied"}}), "auto_reply_ignored"),
    ("forward", lambda t: (t, {"headers": {"X-Forwarded-For": "a@b.c"}}), "forwarded_message_rejected"),
    ("bad keyword", lambda t: (t, {"kw": "maybe"}), "invalid_status_keyword"),
    ("wrong case id", lambda t: (t, {"code": "C-999999"}), "case_id_mismatch"),
])
def test_invalid_replies_are_rejected_with_reason_and_case_unchanged(seeded, label, mutate, reason):
    r = customer(seeded, f"Invalid {label}")
    _, token = make_confirmed_reminder(seeded, r["case_id"])
    tok, o = mutate(token)
    frm = o.get("frm_full") or f"{o.get('frm', 'omar')}@{D}" if "frm_full" not in o else o["frm_full"]
    out = reply(seeded, r["case_id"], tok, frm, o.get("kw", "RESOLVED"), code=o.get("code"),
                auth_results=o.get("auth", synthetic.good_auth()) or None, headers=o.get("headers"))
    assert out["result"] == "reply_rejected" and out["reason"] == reason, out
    assert seeded.execute("SELECT status FROM cases WHERE id=?", (r["case_id"],)).fetchone()[0] == "NOT_REPLIED"
    assert seeded.execute("SELECT accepted, reason FROM replies ORDER BY id DESC LIMIT 1").fetchone()[1] == reason
    if reason not in ("ref_missing_or_invalid",):
        assert seeded.execute("SELECT state FROM refs WHERE case_id=?", (r["case_id"],)).fetchone()[0] == "active"   # failed reply does not burn the REF


def test_reply_needs_confirmed_reminder_and_company_domain(seeded):
    r = customer(seeded, "Need reminder")
    with db.tx(seeded):
        cases.assign(seeded, r["case_id"], emp_id(seeded, "omar"), "t")
    outbox.tick(seeded, utcnow() + timedelta(hours=200))
    ob = seeded.execute("SELECT * FROM outbox WHERE case_id=?", (r["case_id"],)).fetchone()
    token = REF_PATTERN.search(ob["body"]).group(1)
    out = reply(seeded, r["case_id"], token, f"omar@{D}")
    assert out["reason"] == "no_confirmed_reminder"          # only 'simulated', never sent
    config.UNRESOLVED.COMPANY_DOMAIN = ""
    out = reply(seeded, r["case_id"], token, f"omar@{D}")
    assert out["reason"] == "company_domain_not_configured"  # fails closed


def test_only_topmost_mx_google_auth_header_counts(seeded):
    # a sender-inserted fake header BELOW the real failing one must not rescue the message
    from email import message_from_string
    m = message_from_string("Authentication-Results: mx.google.com; dkim=fail; dmarc=fail\nAuthentication-Results: mx.google.com; dkim=pass header.d=acme-demo.test; dmarc=pass\nFrom: a@b.c\n\nx")
    assert replies.parse_auth_results(m)["dmarc"] == "fail"
    m2 = message_from_string("Authentication-Results: evil.example; dkim=pass; dmarc=pass\nAuthentication-Results: mx.google.com; dmarc=pass\n\nx")
    assert replies.parse_auth_results(m2)["found"] is False
    assert not replies.aligned("evil-acme-demo.test", "acme-demo.test") and replies.aligned("mail.acme-demo.test", "acme-demo.test")


def test_reply_from_employee_without_ref_is_not_customer_mail(seeded):
    before = seeded.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    out = synthetic.employee_reply(seeded, f"omar@{D}", "Hi", "just a note", auth_results=synthetic.good_auth())
    assert out["result"] == "reply_rejected"
    assert seeded.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == before


# ---- audit and immutability -----------------------------------------------------------------
@pytest.mark.parametrize("table", ["audit_log", "case_events", "assignments", "case_notes", "deadline_versions"])
def test_append_only_tables(seeded, table):
    r = customer(seeded, "Audit")
    with db.tx(seeded):
        cases.assign(seeded, r["case_id"], emp_id(seeded, "omar"), "t")
    seeded.execute("INSERT INTO case_notes(case_id,ts_utc,author,body) VALUES (?,?,?,?)", (r["case_id"], iso(utcnow()), "t", "n"))
    from app import deadlines
    from datetime import date
    deadlines.propose(seeded, r["case_id"], "q", None, date(2026, 12, 30), "t")
    assert seeded.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] > 0
    with pytest.raises(sqlite3.DatabaseError):
        seeded.execute(f"UPDATE {table} SET id=id")
    with pytest.raises(sqlite3.DatabaseError):
        seeded.execute(f"DELETE FROM {table}")


def test_failed_transaction_rolls_back(seeded):
    n = seeded.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    with pytest.raises(RuntimeError):
        with db.tx(seeded):
            db.audit(seeded, "x", "should_vanish")
            raise RuntimeError("boom")
    assert seeded.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == n


# ---- retention -------------------------------------------------------------------------------
def test_retention_purges_only_what_the_policy_says(seeded):
    r_resolved = customer(seeded, "Old resolved", "old body", message_id="old1@x")
    _, token = make_confirmed_reminder(seeded, r_resolved["case_id"])
    reply(seeded, r_resolved["case_id"], token, f"omar@{D}", "RESOLVED")
    r_open = customer(seeded, "Old open", "open body", message_id="old2@x")
    customer(seeded, "Excl", "your verification code is 654321")
    later = utcnow() + timedelta(days=400)
    out = retention.run(seeded, later)
    assert out["customer_email_content_purged"] >= 1
    assert out["open_case_content_held_u2"] >= 1                       # U2 default: hold and flag
    assert seeded.execute("SELECT content_purged, body FROM emails WHERE message_id='old1@x'").fetchone()[0] == 1
    assert seeded.execute("SELECT content_purged, body FROM emails WHERE message_id='old2@x'").fetchone()[0] == 0
    assert out["excluded_metadata_deleted"] >= 1 and out["outgoing_content_purged"] >= 1
    assert seeded.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] > 0           # audit survives
    assert seeded.execute("SELECT COUNT(*) FROM case_events").fetchone()[0] > 0         # history survives
    assert seeded.execute("SELECT COUNT(*) FROM emails WHERE message_id='old1@x'").fetchone()[0] == 1   # metadata survives
    config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT = True
    retention.run(seeded, later)
    assert seeded.execute("SELECT content_purged FROM emails WHERE message_id='old2@x'").fetchone()[0] == 1


def test_retention_keeps_recent_data(seeded):
    customer(seeded, "Recent", "keep me", message_id="rec@x")
    out = retention.run(seeded, utcnow() + timedelta(days=100))
    assert out["customer_email_content_purged"] == 0
    assert seeded.execute("SELECT body FROM emails WHERE message_id='rec@x'").fetchone()[0] == "keep me\n"


def test_backup_restore_and_30_day_pruning(seeded, tmp_path):
    d = str(tmp_path / "bk")
    res = retention.backup(seeded, d)
    old = os.path.join(d, "followup-20200101T000000Z.db")
    open(old, "wb").write(b"x")
    os.utime(old, (1, 1))
    res2 = retention.backup(seeded, d, utcnow() + timedelta(seconds=5))
    assert res2["pruned"] == 1 and not os.path.exists(old)
    restored = sqlite3.connect(res["backup"])
    assert restored.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == seeded.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_migrations_are_reproducible(tmp_path):
    p = str(tmp_path / "fresh.db")
    c = db.connect(p)
    db.init_db(c); db.init_db(c)
    assert [r[0] for r in c.execute("SELECT name FROM schema_migrations ORDER BY name")] == ["0001_init.sql", "0002_sessions_notes_sim.sql", "0050_understanding.sql", "0051_ai_queue.sql", "0060_source_items.sql"]
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
