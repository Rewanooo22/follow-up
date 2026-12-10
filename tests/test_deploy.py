"""Deployment pieces: job recording, the health check and its alert, the CLI exit codes, /healthz, the reverse-proxy
setting (real client address for rate limiting), HSTS, and serve.py's refusal to start with unsafe settings."""
import json
import os
import sys
from datetime import timedelta

import pytest

from app import cli, db, jobs
from app.db import iso, utcnow
from app.web import create_app

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import serve  # noqa: E402


def all_jobs_ok(con, when=None):
    when = when or utcnow()
    for j in ("scheduler_tick", "retention", "backup"):
        con.execute("INSERT INTO job_runs(job,started_utc,finished_utc,ok) VALUES (?,?,?,1)", (j, iso(when), iso(when)))


# ---- run_job ---------------------------------------------------------------------------------------------------
def test_run_job_records_success(con):
    assert jobs.run_job(con, "demo", lambda: {"n": 3}) == {"n": 3}
    r = con.execute("SELECT * FROM job_runs WHERE job='demo'").fetchone()
    assert r["ok"] == 1 and r["finished_utc"] and json.loads(r["detail"]) == {"n": 3}


def test_run_job_records_failure_and_reraises(con):
    def boom():
        con.execute("BEGIN IMMEDIATE")          # a job that dies inside a transaction must not leave it open
        raise RuntimeError("disk full")
    with pytest.raises(RuntimeError):
        jobs.run_job(con, "demo", boom)
    r = con.execute("SELECT * FROM job_runs WHERE job='demo'").fetchone()
    assert r["ok"] == 0 and "disk full" in r["detail"]
    assert not con.in_transaction
    assert con.execute("SELECT COUNT(*) FROM audit_log WHERE action='job_failed'").fetchone()[0] == 1


# ---- check -----------------------------------------------------------------------------------------------------
def test_check_on_a_fresh_install_reports_jobs_that_never_ran(con):
    rep = jobs.check(con)
    assert not rep["ok"] and sum("has never completed" in p for p in rep["problems"]) == 3


def test_check_is_ok_when_jobs_are_recent(con):
    all_jobs_ok(con)
    assert jobs.check(con) == {**jobs.check(con), "ok": True, "problems": []}


def test_check_flags_an_overdue_tick(con):
    all_jobs_ok(con)
    rep = jobs.check(con, utcnow() + timedelta(minutes=45))
    assert not rep["ok"] and any(p.startswith("scheduler_tick: last success") for p in rep["problems"])


def test_check_flags_only_the_latest_failure(con):
    all_jobs_ok(con)
    t = utcnow()
    con.execute("INSERT INTO job_runs(job,started_utc,finished_utc,ok,detail) VALUES ('backup',?,?,0,'OSError: no space')", (iso(t), iso(t)))
    rep = jobs.check(con)
    assert any("backup: last run failed" in p and "no space" in p for p in rep["problems"])
    con.execute("INSERT INTO job_runs(job,started_utc,finished_utc,ok) VALUES ('backup',?,?,1)", (iso(t), iso(t)))
    assert jobs.check(con)["ok"]                                   # recovered: no more alert


def test_check_flags_a_hung_job_and_a_mail_source_error(con):
    all_jobs_ok(con)
    con.execute("INSERT INTO job_runs(job,started_utc) VALUES ('retention',?)", (iso(utcnow() - timedelta(hours=2)),))
    con.execute("INSERT INTO sync_state(source,last_ok_utc,last_error,last_error_utc) VALUES ('gmail',?,?,?)",
                (iso(utcnow() - timedelta(hours=1)), "TimeoutError", iso(utcnow())))
    probs = jobs.check(con)["problems"]
    assert any("never finished" in p for p in probs) and any("mail source gmail" in p for p in probs)


def test_alert_needs_https_and_posts_json(monkeypatch):
    with pytest.raises(ValueError):
        jobs.send_alert("http://hooks.example/x", {"ok": False, "problems": ["a"]})
    sent = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"ok"

    def fake_urlopen(req, timeout):
        sent.update(url=req.full_url, body=json.loads(req.data), method=req.get_method())
        return Resp()
    monkeypatch.setattr(jobs.urllib.request, "urlopen", fake_urlopen)
    jobs.send_alert("https://hooks.example/x", {"ok": False, "checked_utc": "t", "problems": ["backup: has never completed"]})
    assert sent["method"] == "POST" and "backup: has never completed" in sent["body"]["text"]


# ---- CLI -------------------------------------------------------------------------------------------------------
def test_cli_jobs_are_recorded_and_check_exit_codes(dbpath, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "DB_PATH", dbpath)
    monkeypatch.delenv("FU_ALERT_WEBHOOK", raising=False)
    assert cli.main(["check"]) == 2                                # nothing has run yet
    assert cli.main(["tick"]) == 0
    assert cli.main(["retention"]) == 0
    assert cli.main(["backup", "--dir", str(tmp_path / "b")]) == 0
    assert cli.main(["check"]) == 0
    c = db.connect(dbpath)
    assert {r[0] for r in c.execute("SELECT job FROM job_runs WHERE ok=1")} >= {"scheduler_tick", "retention", "backup"}
    c.close()
    assert list((tmp_path / "b").iterdir())


def test_cli_check_calls_the_webhook_when_unhealthy(dbpath, monkeypatch):
    monkeypatch.setattr(cli, "DB_PATH", dbpath)
    calls = []
    monkeypatch.setattr(jobs, "send_alert", lambda url, rep: calls.append((url, rep)))
    assert cli.main(["check", "--webhook", "https://hooks.example/x"]) == 2
    assert calls and calls[0][0] == "https://hooks.example/x" and not calls[0][1]["ok"]


# ---- /healthz -----------------------------------------------------------------------------------------------------
def test_healthz_needs_no_login_and_says_only_ok(app, dbpath):
    c = app.test_client()
    r = c.get("/healthz")
    assert r.status_code == 503 and r.get_json() == {"ok": False}   # no job names, times or errors without a login
    con = db.connect(dbpath)
    all_jobs_ok(con)
    con.close()
    r = c.get("/healthz")
    assert r.status_code == 200 and r.get_json() == {"ok": True}


# ---- reverse proxy: real client address, HSTS ----------------------------------------------------------------
def _failed_login_ips(app, dbpath, headers):
    c = app.test_client()
    page = c.get("/login").get_data(as_text=True)
    import re
    tok = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    c.post("/login", data={"username": "nobody", "password": "x" * 12, "csrf_token": tok}, headers=headers)
    con = db.connect(dbpath)
    try:
        return [r[0] for r in con.execute("SELECT detail FROM audit_log WHERE action='login_failed'")]
    finally:
        con.close()


def test_proxy_hops_uses_the_forwarded_client_address(dbpath, monkeypatch):
    monkeypatch.setenv("FU_PROXY_HOPS", "1")
    app = create_app(dbpath, testing=True)
    assert _failed_login_ips(app, dbpath, {"X-Forwarded-For": "203.0.113.9"}) == ["ip=203.0.113.9"]


def test_without_proxy_hops_the_forwarded_header_is_ignored(dbpath, monkeypatch):
    monkeypatch.delenv("FU_PROXY_HOPS", raising=False)
    app = create_app(dbpath, testing=True)
    assert _failed_login_ips(app, dbpath, {"X-Forwarded-For": "203.0.113.9"}) == ["ip=127.0.0.1"]


def test_hsts_only_when_cookies_are_secure(dbpath, monkeypatch):
    monkeypatch.setenv("FU_COOKIE_SECURE", "1")
    assert "max-age" in create_app(dbpath, testing=True).test_client().get("/login").headers.get("Strict-Transport-Security", "")
    monkeypatch.setenv("FU_COOKIE_SECURE", "0")
    assert "Strict-Transport-Security" not in create_app(dbpath, testing=True).test_client().get("/login").headers


# ---- serve.py preflight ---------------------------------------------------------------------------------------
GOOD = {"FU_COOKIE_SECURE": "1", "FU_PROXY_HOPS": "1", "FU_COMPANY_DOMAIN": "company.example", "FU_DB": "/var/lib/x.db"}


def test_preflight_accepts_a_sane_production_config():
    assert serve.preflight(GOOD) == ([], [])


@pytest.mark.parametrize("env,needle", [
    ({**GOOD, "FU_SIMULATION_LAB": "1"}, "FU_SIMULATION_LAB"),
    ({**GOOD, "FU_COOKIE_SECURE": "0"}, "FU_COOKIE_SECURE"),
])
def test_preflight_refuses_unsafe_settings(env, needle):
    errors, _ = serve.preflight(env)
    assert any(needle in e for e in errors)


@pytest.mark.parametrize("env,needle", [
    ({**GOOD, "FU_COOKIE_SECURE": "0", "FU_ALLOW_HTTP": "1"}, "FU_ALLOW_HTTP"),
    ({**GOOD, "FU_COMPANY_DOMAIN": ""}, "FU_COMPANY_DOMAIN is not set"),
    ({**GOOD, "FU_COMPANY_DOMAIN": "acme-demo.test"}, "synthetic demo domain"),
    ({**GOOD, "FU_HOST": "0.0.0.0"}, "forge X-Forwarded-For"),
    ({**GOOD, "FU_HOST": "0.0.0.0", "FU_PROXY_HOPS": "0"}, "without the HTTPS proxy"),
])
def test_preflight_warnings(env, needle):
    errors, warnings = serve.preflight(env)
    assert not errors and any(needle in w for w in warnings)
