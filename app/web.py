"""Flask application: dashboard (server-rendered) and a small JSON API. Local only.

Security design: every route checks the session and the role on the SERVER. State-changing requests need a CSRF
token (header X-CSRF-Token or form field csrf_token). Cookies are HttpOnly + SameSite=Strict. Templates auto-escape.
All SQL is parameterised. The app binds to 127.0.0.1 only (see run.py). Nothing here can send email.
"""
import json
import os
import secrets
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from flask import Flask, g, jsonify, make_response, redirect, render_template, request, url_for

from . import auth, config, deadlines, jobs, outbox, queries, retention, synthetic
from .cases import RuleError, assign, reopen
from .db import audit, case_event, connect, fmt_local, init_db, iso, parse_iso, tx, utcnow
from .intake import REF_PATTERN

COOKIE = "fu_session"
LOGIN_CSRF_COOKIE = "fu_login_csrf"


def create_app(db_path: str | None = None, testing: bool = False, simulation_lab: bool | None = None) -> Flask:
    """simulation_lab: the Simulation Lab writes synthetic data into the LIVE database, so it is OFF unless asked for
    (argument, or FU_SIMULATION_LAB=1). run.py, the local demo launcher, turns it on."""
    app = Flask(__name__)
    if simulation_lab is None:
        simulation_lab = os.environ.get("FU_SIMULATION_LAB", "0") == "1"
    app.config.update(TESTING=testing, DB_PATH=db_path or config.DB_PATH, MAX_CONTENT_LENGTH=256 * 1024,
                      COOKIE_SECURE=os.environ.get("FU_COOKIE_SECURE", "0") == "1", SIMULATION_LAB=bool(simulation_lab))
    if app.config["DB_PATH"] == ":memory:":
        raise ValueError("use a file path; each request opens its own connection")
    # Behind a reverse proxy (HTTPS), every request comes from the proxy's address. FU_PROXY_HOPS=1 trusts ONE proxy's
    # X-Forwarded-For / X-Forwarded-Proto, so login rate limiting and the audit trail see the real client address.
    # Leave it at 0 when the app is reachable directly: otherwise a client could forge its own address.
    hops = int(os.environ.get("FU_PROXY_HOPS", "0"))
    if hops > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)
    app.config["PROXY_HOPS"] = hops
    boot = connect(app.config["DB_PATH"])
    init_db(boot)
    boot.close()

    # ---- request plumbing -------------------------------------------------------------------------------------
    @app.before_request
    def _open():
        g.con = connect(app.config["DB_PATH"])
        g.user = auth.get_session(g.con, request.cookies.get(COOKIE))
        g.is_api = request.path.startswith("/api/") or request.is_json
        if not app.config["SIMULATION_LAB"] and (request.path == "/simulation" or request.path.startswith("/simulation/")):
            return _deny(404, "Not found.")
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.endpoint != "login":
            if g.user is None:
                return _deny(401, "Authentication required.")
            given = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
            if not auth.csrf_ok(g.user["csrf"], given):
                return _deny(403, "Missing or invalid CSRF token.")

    @app.teardown_request
    def _close(exc):
        con = g.pop("con", None)
        if con is not None:
            con.close()

    @app.after_request
    def _headers(resp):
        resp.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cache-Control"] = "no-store"
        if app.config["COOKIE_SECURE"]:   # served over HTTPS: tell browsers never to use plain HTTP for this site
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        return resp

    def _deny(code: int, msg: str):
        if g.get("is_api") or request.accept_mimetypes.best == "application/json":
            return jsonify(error=msg), code
        if code == 401:
            return redirect(url_for("login"))
        return render_template("error.html", code=code, message=msg), code

    def login_required(f):
        @wraps(f)
        def w(*a, **k):
            if g.user is None:
                return _deny(401, "Authentication required.")
            return f(*a, **k)
        return w

    def require(perm: str):
        def deco(f):
            @wraps(f)
            def w(*a, **k):
                if g.user is None:
                    return _deny(401, "Authentication required.")
                if not auth.allowed(g.user["role"], perm):
                    audit(g.con, g.user["username"], "permission_denied", request.path, perm)
                    return _deny(403, "Your role does not allow this action.")
                return f(*a, **k)
            return w
        return deco

    def _pending():
        con = g.get("con")
        if con is None or g.get("user") is None:
            return 0
        return con.execute("SELECT COUNT(*) FROM review_items WHERE status='open'").fetchone()[0] + con.execute(
            "SELECT COUNT(*) FROM deadline_versions v WHERE v.validation_status='pending_review' AND v.version=(SELECT MAX(version) FROM deadline_versions WHERE deadline_id=v.deadline_id)").fetchone()[0]

    @app.context_processor
    def _ctx():
        return {"user": g.get("user"), "fmt": fmt_local, "tzname": config.UNRESOLVED.TIMEZONE, "can": lambda p: bool(g.get("user")) and auth.allowed(g.user["role"], p),
                "confirmed": config.CONFIRMED, "unresolved": config.UNRESOLVED, "v4_notice": deadlines.V4_NOTICE,
                "pending_count": _pending(), "sim_lab": app.config["SIMULATION_LAB"], "ok": (request.args.get("ok") or "")[:200], "err": (request.args.get("err") or "")[:200]}

    def done(msg: str, to: str, status: int = 200, **extra):
        if g.is_api:
            return jsonify(ok=True, message=msg, **extra), status
        return redirect(to + ("&" if "?" in to else "?") + "ok=" + _q(msg))

    def fail(msg: str, to: str, status: int = 400):
        if g.is_api:
            return jsonify(ok=False, error=msg), status
        return redirect(to + ("&" if "?" in to else "?") + "err=" + _q(msg))

    def _q(s: str) -> str:
        from urllib.parse import quote
        return quote(s[:200])

    def payload() -> dict:
        return (request.get_json(silent=True) or {}) if request.is_json else request.form.to_dict()

    def intarg(v, name="id"):
        try:
            return int(v)
        except (TypeError, ValueError):
            raise RuleError(f"{name} must be a number")

    def numarg(v, name: str, lo: float, hi: float) -> float:
        """A finite number in [lo, hi]. Empty means 0. Anything else is a 400, never a 500."""
        try:
            x = float(v or 0)
        except (TypeError, ValueError):
            raise RuleError(f"{name} must be a number")
        if not (lo <= x <= hi):   # also rejects nan and inf
            raise RuleError(f"{name} must be between {lo:g} and {hi:g}.")
        return x

    @app.errorhandler(RuleError)
    def _rule(e):
        return fail(str(e), request.referrer or url_for("overview"), 400) if not g.is_api else (jsonify(ok=False, error=str(e)), 400)

    @app.errorhandler(404)
    def _404(e):
        return _deny(404, "Not found.")

    @app.errorhandler(413)
    def _413(e):
        return _deny(413, "Request too large.")

    @app.errorhandler(Exception)
    def _500(e):
        from werkzeug.exceptions import HTTPException
        if isinstance(e, HTTPException):
            return _deny(e.code or 500, e.description or "Error")
        app.logger.exception("unhandled error")   # stack trace stays in the server log, never in the response
        return _deny(500, "Something went wrong. The error was logged.")

    # ---- authentication ---------------------------------------------------------------------------------------
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            tok = secrets.token_urlsafe(24)
            resp = make_response(render_template("login.html", login_csrf=tok))
            resp.set_cookie(LOGIN_CSRF_COOKIE, tok, httponly=True, samesite="Strict", secure=app.config["COOKIE_SECURE"], max_age=1800)
            return resp
        if not auth.csrf_ok(request.cookies.get(LOGIN_CSRF_COOKIE, ""), request.form.get("csrf_token")):
            return render_template("login.html", login_csrf="", error="Session expired. Reload the page and try again."), 400
        try:
            token, _ = auth.login(g.con, request.form.get("username", ""), request.form.get("password", ""), request.remote_addr or "?")
        except auth.AuthError as e:
            tok = secrets.token_urlsafe(24)
            resp = make_response(render_template("login.html", login_csrf=tok, error=str(e)), 429 if "Too many" in str(e) else 401)
            resp.set_cookie(LOGIN_CSRF_COOKIE, tok, httponly=True, samesite="Strict", secure=app.config["COOKIE_SECURE"], max_age=1800)
            return resp
        resp = redirect(url_for("overview"))
        resp.set_cookie(COOKIE, token, httponly=True, samesite="Strict", secure=app.config["COOKIE_SECURE"], max_age=auth.ABSOLUTE_HOURS * 3600)
        resp.delete_cookie(LOGIN_CSRF_COOKIE)
        return resp

    @app.post("/logout")
    @login_required
    def logout():
        auth.logout(g.con, request.cookies.get(COOKIE))
        audit(g.con, g.user["username"], "logout")
        resp = redirect(url_for("login"))
        resp.delete_cookie(COOKIE)
        return resp

    # ---- unauthenticated liveness probe for uptime monitors and the reverse proxy ------------------------------
    @app.get("/healthz")
    def healthz():
        """No login. Says only healthy or not (HTTP 200 / 503): no job names, times or errors leave without a login.
        Details: the Health page, or `python -m app.cli check` on the server."""
        ok = jobs.check(g.con)["ok"]
        return jsonify(ok=ok), (200 if ok else 503)

    # ---- pages ------------------------------------------------------------------------------------------------
    @app.get("/")
    @login_required
    def overview():
        return render_template("overview.html", o=queries.overview(g.con), page="overview")

    @app.get("/cases")
    @login_required
    def cases():
        a = request.args
        res = queries.list_cases(g.con, a.get("q", ""), a.get("status", ""), a.get("assignee", ""), a.get("sort", "created"), a.get("dir", "desc"), a.get("page", 1))
        emps = g.con.execute("SELECT id,name FROM employees WHERE active=1 ORDER BY name").fetchall()
        return render_template("cases.html", res=res, emps=emps, args=a, page="cases")

    @app.get("/cases/<int:case_id>")
    @login_required
    def case_page(case_id):
        d = queries.case_detail(g.con, case_id)
        if d is None:
            return _deny(404, "Case not found.")
        emps = g.con.execute("SELECT id,name FROM employees WHERE active=1 ORDER BY name").fetchall()
        return render_template("case_detail.html", d=d, emps=emps, page="cases")

    @app.get("/employees")
    @login_required
    def employees():
        return render_template("employees.html", rows=queries.employees_view(g.con), page="employees")

    @app.get("/review")
    @login_required
    def review():
        return render_template("review.html", q=queries.review_queue(g.con), page="review")

    @app.get("/audit")
    @login_required
    def audit_page():
        return render_template("audit.html", a=queries.audit_view(g.con, request.args.get("kind", "audit"), request.args.get("page", 1)), page="audit")

    @app.get("/health")
    @login_required
    def health_page():
        return render_template("health.html", h=queries.health(g.con), page="health")

    @app.get("/settings")
    @login_required
    def settings_page():
        # the user list is account information: Admins (manage_users) only
        users = g.con.execute("SELECT id,username,role,active,created_utc FROM users ORDER BY id").fetchall() \
            if auth.allowed(g.user["role"], "manage_users") else []
        return render_template("settings.html", page="settings", users=users,
                               roles=config.CONFIRMED.ROLES, perms=auth.PERMISSIONS, assumptions=ASSUMPTIONS)

    @app.get("/simulation")
    @require("simulate")
    def simulation():
        return render_template("simulation.html", page="simulation",
                               cases=g.con.execute("SELECT id, case_code, status, assigned_employee_id FROM cases WHERE status!='RESOLVED' ORDER BY id").fetchall(),
                               outbox=g.con.execute("SELECT o.id, o.outbox_code, o.state, c.case_code FROM outbox o JOIN cases c ON c.id=o.case_id ORDER BY o.id DESC LIMIT 30").fetchall(),
                               mailboxes=[r["address"] for r in g.con.execute("SELECT address FROM source_mailboxes")],
                               scenarios=list(outbox.SCENARIOS), employees=g.con.execute("SELECT id,name,email FROM employees WHERE active=1").fetchall(),
                               company_domain=config.UNRESOLVED.COMPANY_DOMAIN)

    # ---- mutations --------------------------------------------------------------------------------------------
    @app.post("/cases/<int:case_id>/assign")
    @require("assign")
    def assign_case(case_id):
        p = payload()
        emp = p.get("employee_id")
        emp_id = None if emp in (None, "", "none") else intarg(emp, "employee_id")
        back = url_for("case_page", case_id=case_id)
        if g.con.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone() is None:
            return _deny(404, "Case not found.")
        with tx(g.con):
            assign(g.con, case_id, emp_id, g.user["username"])
        return done("Assignment saved.", back)

    @app.post("/cases/<int:case_id>/note")
    @require("note")
    def add_note(case_id):
        body = (payload().get("body") or "").strip()
        if not body or len(body) > 2000:
            raise RuleError("A note must be 1 to 2000 characters.")
        if g.con.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone() is None:
            return _deny(404, "Case not found.")
        with tx(g.con):
            g.con.execute("INSERT INTO case_notes(case_id,ts_utc,author,body) VALUES (?,?,?,?)", (case_id, iso(utcnow()), g.user["username"], body))
            case_event(g.con, case_id, "note_added", g.user["username"])
            audit(g.con, g.user["username"], "case_note_added", str(case_id))
        return done("Note added.", url_for("case_page", case_id=case_id))

    @app.post("/cases/<int:case_id>/reopen")
    @require("reopen_case")
    def reopen_case(case_id):
        with tx(g.con):
            reopen(g.con, case_id, g.user["username"], g.user["role"])
            g.con.execute("UPDATE review_items SET status='done', resolved_utc=?, resolved_by=?, resolution='reopened' WHERE case_id=? AND kind='customer_email_after_resolution' AND status='open'",
                          (iso(utcnow()), g.user["username"], case_id))
        return done("Case reopened. Same Case ID, status NOT_REPLIED, new timer (assumption D7).", url_for("case_page", case_id=case_id))

    @app.post("/cases/<int:case_id>/deadline")
    @require("propose_deadline")
    def propose_deadline(case_id):
        p = payload()
        raw = (p.get("when") or "").strip()
        try:
            when = datetime.fromisoformat(raw) if "T" in raw else date.fromisoformat(raw)
            if isinstance(when, datetime) and when.tzinfo is None:
                from zoneinfo import ZoneInfo
                when = when.replace(tzinfo=ZoneInfo(config.UNRESOLVED.TIMEZONE))
        except ValueError:
            raise RuleError("Date must be YYYY-MM-DD or YYYY-MM-DDTHH:MM.")
        src = p.get("source_email_id")
        src_id = intarg(src, "source_email_id") if src not in (None, "") else None
        if src_id is not None and g.con.execute("SELECT 1 FROM case_emails WHERE case_id=? AND email_id=?", (case_id, src_id)).fetchone() is None:
            raise RuleError("That email does not belong to this case.")
        did = deadlines.propose(g.con, case_id, p.get("quote", ""), src_id, when, g.user["username"])
        return done("Deadline proposed. It is pending Admin review.", url_for("case_page", case_id=case_id), deadline_id=did)

    @app.post("/deadlines/<int:deadline_id>/decide")
    @require("review_deadline")
    def decide_deadline(deadline_id):
        p = payload()
        cur = g.con.execute("SELECT MAX(version) v FROM deadline_versions WHERE deadline_id=?", (deadline_id,)).fetchone()
        if cur is None or cur["v"] is None:
            return _deny(404, "Deadline not found.")
        if intarg(p.get("expected_version"), "expected_version") != cur["v"]:
            return fail("This deadline changed or was already decided. Reload and check.", request.referrer or url_for("review"), 409)
        new_when = None
        if p.get("new_when"):
            try:
                raw = p["new_when"].strip()
                new_when = datetime.fromisoformat(raw) if "T" in raw else date.fromisoformat(raw)
                if isinstance(new_when, datetime) and new_when.tzinfo is None:
                    from zoneinfo import ZoneInfo
                    new_when = new_when.replace(tzinfo=ZoneInfo(config.UNRESOLVED.TIMEZONE))
            except ValueError:
                raise RuleError("Date must be YYYY-MM-DD or YYYY-MM-DDTHH:MM.")
        v = deadlines.decide(g.con, deadline_id, p.get("action", ""), g.user["username"], g.user["role"], p.get("justification"), new_when)
        return done(f"Decision recorded as version {v}. This is Admin review only, not V4 validation.", request.referrer or url_for("review"), version=v)

    @app.post("/review/<int:item_id>/resolve")
    @require("resolve_review")
    def resolve_review(item_id):
        item = g.con.execute("SELECT * FROM review_items WHERE id=?", (item_id,)).fetchone()
        if item is None:
            return _deny(404, "Review item not found.")
        res = (payload().get("resolution") or "").strip()[:500]
        if not res:
            raise RuleError("Write a short resolution note.")
        if item["kind"] == "customer_email_after_resolution":
            raise RuleError("Use 'Reopen case' (Admin) for this item. Dismissing it silently is not allowed.")
        with tx(g.con):
            n = g.con.execute("UPDATE review_items SET status='done', resolved_utc=?, resolved_by=?, resolution=? WHERE id=? AND status='open'",
                              (iso(utcnow()), g.user["username"], res, item_id)).rowcount
            if n:
                audit(g.con, g.user["username"], "review_resolved", str(item_id), res)
        return done("Review item closed." if n else "Already closed.", url_for("review"))

    @app.post("/users")
    @require("manage_users")
    def create_user():
        p = payload()
        try:
            auth.create_user(g.con, p.get("username", ""), p.get("password", ""), p.get("role", ""), g.user["username"])
        except auth.AuthError as e:
            raise RuleError(str(e))
        return done("User created.", url_for("settings_page"))

    @app.post("/users/<int:uid>/active")
    @require("manage_users")
    def user_active(uid):
        want = 1 if str(payload().get("active")) in ("1", "true", "True") else 0
        u = g.con.execute("SELECT username, role FROM users WHERE id=?", (uid,)).fetchone()
        if u is None:
            return _deny(404, "User not found.")
        if uid == g.user["user_id"] and not want:
            raise RuleError("You cannot deactivate your own account.")
        if not want and u["role"] == "Admin" and g.con.execute("SELECT COUNT(*) FROM users WHERE role='Admin' AND active=1").fetchone()[0] <= 1:
            raise RuleError("At least one active Admin is required.")
        with tx(g.con):
            g.con.execute("UPDATE users SET active=? WHERE id=?", (want, uid))
            if not want:
                g.con.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            audit(g.con, g.user["username"], "user_active_changed", u["username"], f"active={want}")
        return done("User updated.", url_for("settings_page"))

    @app.post("/outbox/<int:oid>/cancel")
    @require("cancel_outbox")
    def cancel_outbox(oid):
        try:
            outbox.cancel(g.con, oid, g.user["username"])
        except ValueError as e:
            raise RuleError(str(e))
        return done("Simulated reminder cancelled and its REF revoked.", request.referrer or url_for("overview"))

    # ---- simulation lab (Admin). SYNTHETIC input only; goes through the same code as real intake would. -------
    @app.post("/simulation/customer-email")
    @require("simulate")
    def sim_customer():
        p = payload()
        r = synthetic.deliver_customer_email(g.con, (p.get("from") or "customer@example.com")[:200], (p.get("mailbox") or "")[:200],
                                              (p.get("subject") or "(no subject)")[:300], (p.get("body") or "")[:20000],
                                              in_reply_to=(p.get("in_reply_to") or None))
        audit(g.con, g.user["username"], "sim_customer_email", None, r.get("result"))
        return done(f"Synthetic email processed: {r.get('result')}.", url_for("simulation"), result=r.get("result"), case_id=r.get("case_id"))

    @app.post("/simulation/tick")
    @require("simulate")
    def sim_tick():
        hours = numarg(payload().get("hours_ahead"), "hours_ahead", 0, 24 * 30)
        now = utcnow() + timedelta(hours=hours)
        g.con.execute("INSERT INTO job_runs(job,started_utc) VALUES ('scheduler_tick',?)", (iso(utcnow()),))
        jid = g.con.execute("SELECT last_insert_rowid()").fetchone()[0]
        r = outbox.tick(g.con, now)
        g.con.execute("UPDATE job_runs SET finished_utc=?, ok=1, detail=? WHERE id=?", (iso(utcnow()), json.dumps(r) + f" virtual_now={iso(now)}", jid))
        return done(f"Scheduler ran at virtual time {fmt_local(iso(now))}: {r['simulated_created']} simulated reminder(s), {r['unassigned_flagged']} unassigned flagged.", url_for("simulation"), **r)

    @app.post("/simulation/scenario")
    @require("simulate")
    def sim_scenario():
        p = payload()
        try:
            r = outbox.run_synthetic_scenario(g.con, intarg(p.get("outbox_id"), "outbox_id"), p.get("scenario", ""))
        except ValueError as e:
            raise RuleError(str(e))
        return done(f"SYNTHETIC reconciliation finished in state {r['final_state']}. This is not a Gmail test (TV2 not tested).", url_for("simulation"), **r)

    @app.post("/simulation/reply")
    @require("simulate")
    def sim_reply():
        p = payload()
        cid = intarg(p.get("case_id"), "case_id")
        case = g.con.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
        if case is None:
            raise RuleError("Case not found.")
        ob = g.con.execute("SELECT * FROM outbox WHERE case_id=? ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
        token = None
        if ob and ob["body"]:
            m = REF_PATTERN.search(ob["body"])
            token = m.group(1) if m else None
        ref_mode = p.get("ref", "valid")
        token = {"valid": token, "invalid": "AAAAAAAAAAAAAAAA", "missing": None}.get(ref_mode, token)
        sender_kind = p.get("sender", "assigned")
        if sender_kind == "assigned":
            if case["assigned_employee_id"] is None:
                raise RuleError("This case has no assigned employee.")
            sender = g.con.execute("SELECT email FROM employees WHERE id=?", (case["assigned_employee_id"],)).fetchone()["email"]
        elif sender_kind == "outsider":
            sender = "attacker@evil.example"
        else:
            row = g.con.execute("SELECT email FROM employees WHERE id=?", (intarg(sender_kind, "sender"),)).fetchone()
            if row is None:
                raise RuleError("Employee not found.")
            sender = row["email"]
        kw = (p.get("keyword") or "REPLIED")[:30]
        subject = f"Re: [{case['case_code']}]" + (f" [REF:{token}]" if token else "")
        body = f"{kw}\n\nThanks.\n\nCase ID: {case['case_code']}\n"
        headers = {}
        auth_results = {"good": synthetic.good_auth(), "bad": synthetic.bad_auth(), "none": None}.get(p.get("auth", "good"))
        kind = p.get("kind", "normal")
        if kind == "ooo":
            headers["Auto-Submitted"] = "auto-replied"
            subject = "Automatic reply: " + subject
        if kind == "forward":
            headers["X-Forwarded-For"] = "someone@example.com"
        hours = numarg(p.get("hours_ahead"), "hours_ahead", 0, 24 * 30)
        r = synthetic.employee_reply(g.con, sender, subject, body, auth_results=auth_results, headers=headers,
                                     received_utc=utcnow() + timedelta(hours=hours))
        return done(f"Synthetic reply {r.get('result')}: {r.get('reason', '')}. Authentication evidence here is simulated, not real Gmail (TV1 not tested).",
                    url_for("simulation"), result=r.get("result"), reason=r.get("reason"), checks=r.get("checks"))

    @app.post("/simulation/retention")
    @require("simulate")
    def sim_retention():
        # DRY RUN: reports what retention WOULD remove at the virtual time and rolls everything back. A simulation must
        # never purge real content or end real sessions. The real run is `python -m app.cli retention`.
        days = numarg(payload().get("days_ahead"), "days_ahead", 0, 3650)
        r = retention.run(g.con, utcnow() + timedelta(days=days), g.user["username"], dry_run=True)
        return done("Retention DRY RUN at virtual time, nothing was changed: " + json.dumps(r), url_for("simulation"), **r)

    # ---- JSON API (read) --------------------------------------------------------------------------------------
    @app.get("/api/v1/overview")
    @login_required
    def api_overview():
        return jsonify(queries.overview(g.con))

    @app.get("/api/v1/cases")
    @login_required
    def api_cases():
        a = request.args
        return jsonify(queries.list_cases(g.con, a.get("q", ""), a.get("status", ""), a.get("assignee", ""), a.get("sort", "created"), a.get("dir", "desc"), a.get("page", 1)))

    @app.get("/api/v1/cases/<int:case_id>")
    @login_required
    def api_case(case_id):
        d = queries.case_detail(g.con, case_id)
        return (jsonify(d), 200) if d else (jsonify(error="not found"), 404)

    @app.get("/api/v1/review")
    @login_required
    def api_review():
        return jsonify(queries.review_queue(g.con))

    @app.get("/api/v1/health")
    @login_required
    def api_health():
        return jsonify(queries.health(g.con))

    @app.get("/api/v1/me")
    @login_required
    def api_me():
        return jsonify(username=g.user["username"], role=g.user["role"], csrf_token=g.user["csrf"])

    from .understanding.web_patch import register as _register_ai
    _register_ai(app, require, done, fail, _deny)

    return app


ASSUMPTIONS = [
    ("D27 / P1", "Timezone Africa/Cairo; no holidays configured", "FU_TIMEZONE; config.UNRESOLVED.HOLIDAYS"),
    ("C2, C3, P7", "Manual assignment only; automatic assignment by source mailbox stays OFF", "config.UNRESOLVED.ASSIGN_BY_MAILBOX_AUTO"),
    ("D31", "An email matching both masking and exclusion is EXCLUDED (exclusion first)", "config.UNRESOLVED.EXCLUSION_BEFORE_MASKING"),
    ("D32 / P6", "Rule-based masking and exclusion, no AI. Exact method not approved", "app/filters.py"),
    ("D7 / P5", "After reopening: status NOT_REPLIED, new timer. Customer email on a RESOLVED case waits for the Admin", "app/cases.py reopen()"),
    ("D16 / P2-P4", "Reviewers may assign, add notes, propose deadlines and close review items. Only the Admin reviews deadlines, reopens and manages users. Viewers read only", "app/auth.py PERMISSIONS"),
    ("D24", "Simulated reminders use a separate simulated timer. The real timer never moves on a simulation", "app/outbox.py"),
    ("D17", "Overdue shown two ways: past a confirmed deadline, and no update for 48 hours", "config.UNRESOLVED.OVERDUE_NO_REPLY_HOURS"),
    ("8.4", "An unassigned case at its reminder time creates a review item and no reminder", "app/outbox.py tick()"),
    ("U2", "Customer email content on an open case is NOT deleted at one year; it is held and flagged", "config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT"),
    ("D11", "Employee reply format: one keyword on the first line (REPLIED, IN_PROGRESS, RESOLVED), REF in the subject, Case ID present. English only", "app/replies.py"),
    ("R14", "Company domain for the DKIM alignment check is not provided; checks fail closed until FU_COMPANY_DOMAIN is set", "FU_COMPANY_DOMAIN"),
]
