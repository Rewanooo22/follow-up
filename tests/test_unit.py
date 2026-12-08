from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app import auth, config, deadlines, filters, retention, schedule
from app.cases import RuleError, reopen

CAIRO = ZoneInfo("Africa/Cairo")


def cairo(y, m, d, h=0, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=CAIRO).astimezone(timezone.utc)


# ---- masking -------------------------------------------------------------------------------
def test_mask_valid_card_and_keep_invalid_number():
    t, c = filters.mask_text("card 4111 1111 1111 1111 and order 1234 5678 9012 3456")
    assert "[MASKED-CARD]" in t and c["card"] == 1
    assert "4111" not in t
    assert "1234 5678 9012 3456" in t  # fails Luhn: not a card, not masked


def test_mask_national_id_iban_and_labelled_account():
    t, c = filters.mask_text("ID 29801011234567; IBAN GB82 WEST 1234 5698 7654 32; account number: 123456789012")
    assert c["national_id"] == 1 and c["iban"] == 1 and c["bank_account"] == 1
    assert "29801011234567" not in t and "WEST" not in t and "123456789012" not in t


def test_mask_leaves_ordinary_numbers():
    t, c = filters.mask_text("Quotation 4471 for 15/12/2026, total 12,500 EGP")
    assert t == "Quotation 4471 for 15/12/2026, total 12,500 EGP" and sum(c.values()) == 0


@pytest.mark.parametrize("body,cat", [
    ("my password is Hunter2Hunter2", "password"),
    ("Your verification code is 482913", "login_code"),
    ("api_key = sk_live_abcdefghijklmnop1234", "authentication_token"),
    ("please see my resignation letter", "unrelated_hr"),
])
def test_exclusion_categories(body, cat):
    r = filters.check_exclusion("a@example.com", "hello", body)
    assert r.excluded and r.category == cat


def test_exclusion_irrelevant_sender():
    assert filters.check_exclusion("no-reply@x.example", "hi", "hello").category == "irrelevant"


def test_normal_email_not_excluded():
    assert not filters.check_exclusion("buyer@example.com", "Quotation", "Please send the quotation").excluded


def test_mixed_email_exclusion_first_default_and_alternative():
    body = "password is Abcd1234Abcd and card 4111 1111 1111 1111"
    r = filters.apply_filter("a@example.com", "s", body, exclusion_first=True)
    assert r.excluded and r.body == ""        # nothing kept, so nothing to mask
    r2 = filters.apply_filter("a@example.com", "s", body, exclusion_first=False)
    assert r2.excluded                          # alternative order still catches the password on masked text


def test_apply_filter_never_returns_original_digits():
    r = filters.apply_filter("a@example.com", "s", "pay with 4111-1111-1111-1111 please")
    assert not r.excluded and "4111" not in r.body and r.counts["card"] == 1


# ---- sending window and timers -----------------------------------------------------------------
def test_due_time_is_48_calendar_hours():
    s = cairo(2026, 12, 1, 10)
    assert schedule.due_time(s) - s == timedelta(hours=48)


def test_inside_window_unchanged():
    due = cairo(2026, 12, 2, 10, 30)       # Wednesday
    assert schedule.next_send_time(due) == due


def test_before_window_same_day_waits_until_0900():
    due = cairo(2026, 12, 2, 7, 0)         # Wednesday 07:00
    assert schedule.next_send_time(due) == cairo(2026, 12, 2, 9)


def test_at_1700_is_outside_window():
    due = cairo(2026, 12, 2, 17, 0)
    assert schedule.next_send_time(due) == cairo(2026, 12, 3, 9)   # Thursday 09:00


def test_friday_and_saturday_move_to_sunday():
    assert date(2026, 12, 4).weekday() == 4  # Friday
    assert schedule.next_send_time(cairo(2026, 12, 4, 11)) == cairo(2026, 12, 6, 9)  # Sunday
    assert schedule.next_send_time(cairo(2026, 12, 5, 11)) == cairo(2026, 12, 6, 9)


def test_thursday_evening_goes_to_sunday():
    assert schedule.next_send_time(cairo(2026, 12, 3, 18)) == cairo(2026, 12, 6, 9)


def test_holiday_is_skipped_when_configured():
    due = cairo(2026, 12, 6, 10)  # Sunday
    assert schedule.next_send_time(due, holidays=("2026-12-06",)) == cairo(2026, 12, 7, 9)


def test_sunday_is_a_working_day():
    assert schedule.next_send_time(cairo(2026, 12, 6, 12)) == cairo(2026, 12, 6, 12)


def test_date_only_deadline_defaults_to_0900():
    assert schedule.default_deadline_time(date(2026, 12, 15)) == cairo(2026, 12, 15, 9)


def test_dst_is_handled_by_zone_not_by_fixed_offset():
    # Egypt DST: a summer date uses UTC+3. 09:00 local must still be 09:00 local.
    t = schedule.default_deadline_time(date(2026, 7, 15)).astimezone(CAIRO)
    assert t.hour == 9


# ---- retention ---------------------------------------------------------------------------------
def test_retention_cutoffs_match_confirmed_values():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    c = retention.cutoffs(now)
    assert now - c["customer_email"] == timedelta(days=365)
    assert now - c["outgoing"] == timedelta(days=7)
    assert now - c["excluded_meta"] == timedelta(days=30)
    assert now - c["job_logs"] == timedelta(days=7)
    assert now - c["backups"] == timedelta(days=30)


# ---- permissions -------------------------------------------------------------------------------
def test_role_matrix():
    assert auth.allowed("Admin", "review_deadline")
    assert not auth.allowed("Reviewer", "review_deadline")
    assert not auth.allowed("Viewer", "review_deadline")
    assert auth.allowed("Admin", "reopen_case") and not auth.allowed("Reviewer", "reopen_case")
    assert not auth.allowed("Viewer", "assign") and auth.allowed("Reviewer", "assign")
    config.UNRESOLVED.REVIEWER_CAN_ASSIGN = False
    assert not auth.allowed("Reviewer", "assign")
    assert not auth.allowed("Nobody", "view")


def test_password_policy_and_hashing(con):
    with pytest.raises(auth.AuthError):
        auth.create_user(con, "x", "short", "Admin")
    with pytest.raises(auth.AuthError):
        auth.create_user(con, "x", "long-enough-password", "Boss")
    auth.create_user(con, "ok", "long-enough-password", "Viewer")
    h = con.execute("SELECT pw_hash FROM users WHERE username='ok'").fetchone()[0]
    assert "long-enough-password" not in h and h.startswith(("scrypt:", "pbkdf2:"))
    with pytest.raises(auth.AuthError):
        auth.create_user(con, "ok", "long-enough-password", "Viewer")


# ---- deadlines ---------------------------------------------------------------------------------
def _case(con):
    from app import seed
    seed.seed(con, "demo-password-1234")
    return con.execute("SELECT id FROM cases ORDER BY id LIMIT 1").fetchone()[0]


def test_deadline_versioning_and_admin_only(seeded):
    cid = seeded.execute("SELECT id FROM cases ORDER BY id DESC LIMIT 1").fetchone()[0]
    did = deadlines.propose(seeded, cid, "by 20/12/2026", None, date(2026, 12, 20), "reviewer")
    with pytest.raises(RuleError):
        deadlines.decide(seeded, did, "confirm", "reviewer", "Reviewer")
    v = deadlines.decide(seeded, did, "confirm", "admin", "Admin")
    assert v == 2
    v = deadlines.decide(seeded, did, "correct", "admin", "Admin", "customer said 22nd", date(2026, 12, 22))
    assert v == 3
    rows = seeded.execute("SELECT version, validation_status, approver, original_quote FROM deadline_versions WHERE deadline_id=? ORDER BY version", (did,)).fetchall()
    assert [r[0] for r in rows] == [1, 2, 3] and rows[0][1] == "pending_review" and rows[2][2] == "admin"
    assert all(r[3] == "by 20/12/2026" for r in rows)   # original quote preserved on every version


def test_deadline_rules(seeded):
    cid = seeded.execute("SELECT id FROM cases LIMIT 1").fetchone()[0]
    with pytest.raises(RuleError):
        deadlines.propose(seeded, cid, "  ", None, date(2026, 12, 20), "a")        # quote required (R12)
    did = deadlines.propose(seeded, cid, "q", None, date(2026, 12, 20), "a")
    with pytest.raises(RuleError):
        deadlines.decide(seeded, did, "reject", "admin", "Admin")                 # reject needs justification
    with pytest.raises(RuleError):
        deadlines.decide(seeded, did, "set_manually", "admin", "Admin", "why")    # needs a date
    with pytest.raises(RuleError):
        deadlines.decide(seeded, did, "nonsense", "admin", "Admin")


def test_deadline_versions_cannot_be_edited(seeded):
    import sqlite3
    with pytest.raises(sqlite3.DatabaseError):
        seeded.execute("UPDATE deadline_versions SET validation_status='confirmed'")
    with pytest.raises(sqlite3.DatabaseError):
        seeded.execute("DELETE FROM deadline_versions")


def test_reopen_requires_admin_and_resolved(seeded):
    cid = seeded.execute("SELECT id FROM cases LIMIT 1").fetchone()[0]
    with pytest.raises(RuleError):
        reopen(seeded, cid, "x", "Reviewer")
    with pytest.raises(RuleError):
        reopen(seeded, cid, "x", "Admin")  # not resolved
