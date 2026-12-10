# Customer Email Follow-up Monitoring — local simulation build

A working **local** implementation of the Customer Email Monitoring specification (v0.4).
By default everything runs on one machine, offline, with **synthetic data only**. The Gmail source is read-only and
switched off until it is approved and enabled (`docs/GMAIL.md`). The system never sends email and never calls an
external AI service.

| Item | Status |
| --- | --- |
| Runs locally with synthetic data | **WORKING** (tested, see "Tests") |
| Gmail connection (read the inbox) | **BUILT, OFF by default, NOT CONNECTED.** Read-only (`gmail.readonly`), tested against a fake Gmail API only. Connecting needs Rory's approval: `docs/GMAIL.md` |
| Real email sending | **NOT BUILT — locked by design** (no code path can send) |
| n8n orchestration | **REPLACED** by plain Python jobs (`outbox.tick`, `intake.run_source`) |
| PostgreSQL | **NOT TESTED** — the schema is SQLite; written to stay portable, but never run on PostgreSQL |
| Claude API / AI extraction | **DEFERRED** (no key, no credits, not called) |
| V4 deadline validation gate | **NOT IMPLEMENTED** (the business rule was never specified; see `docs/DECISIONS.md`) |
| TV1 (real Gmail end-to-end test) | **NOT TESTED**. A read-only diagnosis exists for it: `app.cli gmail-diagnose` (`docs/GMAIL.md` step 4) |
| TV2 (real reconciliation test) | **NOT TESTED** |
| Production deployment | **NOT DONE**. Deployment kit ready: `serve.py` (waitress), HTTPS proxy configs, systemd timers, health check and alerts. See `docs/DEPLOY.md` |

Labels used everywhere in this project: **CONFIRMED** (the user stated it), **ASSUMPTION — NOT USER-CONFIRMED**
(a default chosen to keep the build moving), **DEFERRED**, **NOT TESTED**.

---

## 1. Run it

Requires Python 3.10 or newer. No other services.

```bash
cd followup_system
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python -m app.cli initdb             # create the database and apply migrations
python -m app.cli seed --password "demo-password-1234"
python run.py                        # http://127.0.0.1:5055  (local demo; for a real server see docs/DEPLOY.md)
```

`seed` creates three demo users and a few synthetic cases. Without `--password` it generates a random one and
prints it once.

| Username | Role | What the role may do |
| --- | --- | --- |
| `admin` | Admin | Everything, including deadline review, reopening a resolved case, users, the simulation lab |
| `reviewer` | Reviewer | Assign cases, add notes, propose deadlines, close review items. **Cannot** review deadlines, reopen, manage users |
| `viewer` | Viewer | Read only |

The server binds to `127.0.0.1` only. Stop it with Ctrl+C. Delete `data/followup.db` to start over.

`start.sh` does the same steps in one go on macOS/Linux.

### Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `FU_DB` | `data/followup.db` | SQLite file path |
| `FU_PORT` | `5055` | Local port |
| `FU_TIMEZONE` | `Africa/Cairo` | Timezone for the send window, display, and the default deadline time |
| `FU_COMPANY_DOMAIN` | `acme-demo.test` (set by `run.py`) | Domain used for the DKIM alignment check. Synthetic. **Set this to the real company domain before any real use** |
| `FU_COOKIE_SECURE` | `0` | Set to `1` behind HTTPS (adds `Secure` to cookies) |
| `FU_OUTBOX_DIR` | `data/outbox_files` | Where simulated reminder files are written |
| `FU_HOST`, `FU_THREADS` | `127.0.0.1`, `8` | `serve.py` only: bind address and worker threads |
| `FU_PROXY_HOPS` | `0` | Number of trusted reverse proxies in front. `1` behind Caddy or nginx, so the real client address is used for the login rate limit and the audit log |
| `FU_BACKUP_DIR` | `data/backups` | Where `app.cli backup` writes |
| `FU_ALERT_WEBHOOK` | (empty) | https URL that `app.cli check` POSTs a JSON alert to when unhealthy |
| `FU_SIMULATION_LAB` | `0` (`run.py` sets `1`) | Shows the Admin-only Simulation Lab, which writes synthetic data into the **live** database. Leave it at `0` anywhere real data is kept. Its retention button is always a dry run |

---

## 2. What is in the box

```
followup_system/
├── run.py                    start the dashboard (127.0.0.1:5055)
├── start.sh                  venv + install + initdb + seed + run
├── requirements.txt          flask, pytest
├── app/
│   ├── config.py             CONFIRMED constants + UNRESOLVED defaults (each one labelled)
│   ├── migrations/           0001_init.sql, 0002_sessions_notes_sim.sql
│   ├── db.py                 migration runner, transactions, audit log, local time formatting
│   ├── auth.py               scrypt passwords, server-side sessions, login rate limit, permission matrix
│   ├── filters.py            masking (card / IBAN / national ID / labelled account) and exclusion rules
│   ├── schedule.py           48-hour timer, Sun–Thu 09:00–17:00 send window, next-window delay
│   ├── mailsource.py         folder source (.eml files) + Gmail read-only source (off unless FU_GMAIL_ENABLED=1)
│   ├── intake.py             one delivery copy in: dedupe, filter, mask, thread match, case create/link
│   ├── cases.py              case status transitions, assignment history, reopen
│   ├── outbox.py             reminder planning, simulation states, synthetic reconciliation runner
│   ├── replies.py            reply validation in a fixed order, REF single use, status keyword
│   ├── deadlines.py          append-only deadline versions, Admin-only decisions
│   ├── retention.py          the six retention rules, backup
│   ├── synthetic.py          builds synthetic MIME messages (customer email, employee reply)
│   ├── seed.py               demo users, employees, mailboxes, cases
│   ├── queries.py            read models for the dashboard
│   ├── web.py                Flask app: pages, JSON read API, simulation lab, CSRF, headers, RBAC
│   ├── cli.py                initdb / seed / create-user / tick / ingest-dir / retention / backup / gmail
│   ├── templates/            13 Jinja templates (server-rendered, auto-escaped)
│   └── static/               app.css, app.js (no CDN, no inline script)
├── tests/
│   ├── test_unit.py          28 tests: schedule, masking, status rules, sessions, retention maths
│   ├── test_integration.py   54 tests: intake, threading, dedupe, reminders, replies, deadlines, retention
│   └── test_web.py           42 tests: auth, sessions, CSRF, RBAC, injection, XSS, full journey
└── docs/
    ├── DECISIONS.md          decision register: CONFIRMED vs ASSUMPTION, with what changes each one
    └── RUNBOOK.md            what to click to see each behaviour by hand
```

### Pages

| Page | What it shows |
| --- | --- |
| Overview | Open cases by status, overdue (past a confirmed deadline / no update in 48h), pending review, recent activity |
| Cases | Filter and sort by status, assignee, free text. Page through results |
| Case detail | Emails and their delivery copies, masked-field count, timeline, assignment history, deadline versions, reminder trail, replies (accepted and rejected with the reason), notes |
| Employee Monitoring | Per employee: assigned cases, statuses, last reply, overdue count |
| Review Queue | Items that need a human: uncertain thread match, unassigned reminder, customer email after resolution |
| History and Audit | Append-only audit log; filter by kind |
| System Health | Database, migration version, scheduler runs, simulated outbox counts, safety flags (sending off, kill switch on, AI off, TV1/TV2 not passed) |
| Settings | Roles and permissions, users, and every assumption this build is running on |
| Simulation Lab (Admin) | Create a synthetic customer email, run the scheduler at a virtual time, run a synthetic reconciliation, send a synthetic employee reply, run retention |

---

## 3. How the core flow behaves

1. **Intake.** A delivery copy is read from a local folder (or built by the simulation lab), deduplicated on the
   provider id and the Message-ID, filtered (password / login code / token / HR / irrelevant → not stored at all),
   then masked (card, IBAN, national ID, labelled account number) before anything is written to the database.
2. **Case creation or linking.** A reply in an existing thread, or a subject carrying a case code, links to that
   case. An uncertain match goes to the Review Queue and is **never** merged automatically. A new thread creates a
   case with status `NOT_REPLIED` and starts the **48 calendar-hour** timer.
3. **Assignment.** Manual only. Automatic assignment by source mailbox exists but is **OFF** by default
   (ASSUMPTION). An unassigned case at its reminder time raises a review item instead of a reminder.
4. **Reminder planning.** At 48 hours the reminder is due. It is scheduled into the next permitted window
   (Sunday–Thursday, 09:00–17:00 Cairo). The outbox row is written in **shadow mode**: state `simulated`, nothing is
   sent, and only a separate simulated timer moves.
5. **Reconciliation (simulated).** The Simulation Lab walks a reminder through the synthetic scenarios
   (`found_at_2`, `found_at_10`, `found_at_30`, `found_at_60`, `never_found`). Only `sent_confirmed` restarts the
   real timer. `approved_to_send` and `sending` are locked and unreachable — that is the send-safety boundary.
6. **Reply validation.** In a fixed order: sender in the employee directory and an exact address match →
   not an auto-reply → not forwarded → Google auth evidence passes for the company domain → REF present and unused →
   REF bound to this recipient → status keyword valid → Case ID matches → state allows the change. The REF is
   single-use. A rejected reply is stored with its reason and the case does not move.
7. **Deadlines.** A deadline can be proposed with its original quote and source email. Every decision is a new
   append-only version carrying the source and the approver. **Only the Admin** may decide (CONFIRMED, C7).
   This is Admin review, **not** V4 validation — V4 is not implemented.
8. **Resolution and reopening.** `RESOLVED` closes the case. Only the Admin may reopen the **same** Case ID
   (CONFIRMED, C13); it goes back to `NOT_REPLIED` with a new timer. A customer email arriving on a resolved case
   raises a review item and waits for the Admin.
9. **Retention.** Six rules (one year for closed cases, seven days for excluded metadata, thirty days for job logs,
   seven days for backups, thirty days for sessions and login attempts, one year for open-case content held and
   flagged rather than deleted — the last is an ASSUMPTION, U2).

---

## 4. Tests

Run the whole suite:

```bash
cd followup_system
PYTHONPATH=. python3 -m pytest tests/ -q
```

Result on Python 3.10.12 / Flask 3.1.3, this build:

```
124 passed in 54.75s
```

| File | Tests | Result |
| --- | --- | --- |
| `tests/test_unit.py` | 28 | passed |
| `tests/test_integration.py` | 54 | passed |
| `tests/test_web.py` | 42 | passed |
| **Total** | **124** | **124 passed, 0 failed, 0 skipped** |

Nothing is skipped, nothing is xfail, and no test is weakened to pass. What the tests actually cover:

* **Unit** — the 48h timer and window maths across weekends and holidays, masking patterns (including Luhn-valid
  and invalid card numbers), status transition table, permission matrix, session hashing, retention cutoffs.
* **Integration** — real SQLite database, real migrations: duplicate delivery copies become one email; a thread reply
  links to the same case; an uncertain match goes to review; excluded content never reaches the database; masked
  digits are not stored; a reminder is created only after the timer; the real timer never moves on a simulation; a
  resolved case gets no reminder; every synthetic reconciliation scenario lands in the right state; the REF is
  single-use; ten kinds of invalid reply are rejected with the right reason and the case does not move; retention
  purges exactly what the policy says and nothing else; a failed transaction rolls back; migrations are reproducible.
* **Web** — unauthenticated pages redirect, unauthenticated API is 401; wrong password refused; unknown user and
  wrong password are indistinguishable; five failures lock the account; the session cookie is `HttpOnly` +
  `SameSite=Strict`; logout ends the session server-side; idle and absolute expiry are enforced; missing or wrong
  CSRF is 403 and changes nothing; the Viewer is forbidden on every mutation; the Reviewer is forbidden on deadline
  review, reopening, user management and the lab; the configurable Reviewer-assign switch works; a denied permission
  is audited; SQL injection through every search parameter is harmless; a malicious subject is escaped on the list
  page and the detail page; security headers are present; an oversized request is 413; an invalid note or date is
  rejected and changes nothing; a stale `expected_version` is a 409, not a silent overwrite; a rejected deadline
  needs a justification; the audit log is read-only over HTTP; the last active Admin cannot be deactivated; a
  deactivated user's sessions are killed; and one full journey: synthetic customer email → assign → scheduler →
  reconciliation → accepted reply → REF replay refused → deadline proposed and decided → second cycle → RESOLVED →
  reopen the same Case ID → everything visible in the timeline and audit.

---

## 5. Bugs found and fixed while building (real fixes, each with a regression test)

1. **The DKIM signing-domain check read the wrong capture group.** `header.i=` (which Gmail actually writes) was
   ignored, so a genuine employee reply could be rejected, and the check could accept the wrong domain. Fixed by
   parsing `header.d=` or `header.i=` explicitly. Regression: `test_only_topmost_mx_google_auth_header_counts`.
2. **A reply from an unknown sender became a new customer case.** The directory check ran before the reply
   detection, so an outsider answering a reminder was treated as a fresh customer email. Fixed: a message that
   carries a REF or answers one of our outbound Message-IDs is always routed to reply validation, so it is recorded
   as a rejected reply (`sender_not_in_directory`). Regression:
   `test_invalid_replies_are_rejected_with_reason_and_case_unchanged[outsider]`.
3. **A late scheduler run could produce two reminders for one cycle.** The simulated timer restarted at the planned
   send time, so a run at the same instant as the previous one immediately became due again. Fixed: the next cycle
   starts at the later of the planned send time and the actual run time. Regression:
   `test_tick_before_48h_does_nothing_and_after_creates_one_simulated`.
4. **Rejected replies were invisible in the case timeline.** They were stored in the replies table and the audit log
   but not on the case, so a reviewer could not see that a reply had been attempted. Fixed: both accepted and
   rejected replies now write a case event. Regression: the full-journey test asserts the timeline.
5. **The reply timer restarted when the job ran, not when the message arrived.** After any intake delay the case
   would get a later due time than it should. Fixed: the timer restarts at the message's received time.

---

## 6. Security

**Implemented and tested**

* Passwords: scrypt hashes (werkzeug), minimum 12 characters, no plaintext anywhere.
* Sessions: random 256-bit token in an `HttpOnly`, `SameSite=Strict` cookie; only the SHA-256 of the token is
  stored; 30-minute idle timeout and 8-hour absolute timeout, both enforced on the server; logout deletes the row.
* Login rate limit: five failures per username or per IP within 15 minutes locks that key; unknown usernames take
  the same time as wrong passwords and produce the same message.
* CSRF: every state-changing request needs a token; the login form has its own token bound to a cookie.
* Authorisation: a server-side permission matrix checked on every route; the UI hides what a role cannot do, and
  the server refuses it anyway; every refusal is audited.
* Output: Jinja auto-escaping everywhere; a strict Content-Security-Policy with no `unsafe-inline`; no inline
  scripts or styles; no CDN.
* Headers: `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `Cache-Control: no-store`.
* SQL: every statement is parameterised; injection attempts through search, sort and filter parameters are covered
  by tests.
* Input limits: 256 KB maximum request body (413), length caps on every field.
* Privacy: excluded content is never written to the database at all; masking happens before storage; the database
  stores a masked body plus a count, not the raw digits.
* Append-only tables (`audit_log`, `case_events`, `deadline_versions`, `outbox_events`, `replies`) are protected by
  database triggers; the web layer has no route that edits them.
* Send safety: `sending_enabled=0`, `kill_switch=1`, `ai_enabled=0`, `tv1_passed=0`, `tv2_passed=0` are stored
  settings, and `approved_to_send` / `sending` states are unreachable from any route.

**Not verified in this build**

* No TLS: the app is plain HTTP on loopback. `FU_COOKIE_SECURE=1` only makes sense behind a TLS proxy.
* No penetration test, no dependency audit, no load test, no backup restore drill beyond the unit test.
* Authentication evidence (SPF/DKIM/DMARC) is **parsed from synthetic headers**. Real Gmail header behaviour is
  **TV1 — NOT TESTED**.
* PostgreSQL: the schema is SQLite. If it is ever moved, the triggers, the `INSERT OR IGNORE` statements and the
  date handling must be reviewed.
* Single-process, single-user-at-a-time development server. Not hardened for exposure to a network.

---

## 7. Assumptions this build is running on

Every row is **ASSUMPTION — NOT USER-CONFIRMED** unless the row says CONFIRMED. The same table is rendered on the
Settings page, so nobody has to read this file to find it.

| Decision | Assumption in force | Where to change it |
| --- | --- | --- |
| D27 / P1 | Timezone Africa/Cairo; no public holidays configured | `FU_TIMEZONE`, `config.UNRESOLVED.HOLIDAYS` |
| C2, C3, P7 | Manual assignment only; auto-assignment by source mailbox stays OFF | `config.UNRESOLVED.ASSIGN_BY_MAILBOX_AUTO` |
| D31 | An email that matches both masking and exclusion is EXCLUDED (exclusion first) | `config.UNRESOLVED.EXCLUSION_BEFORE_MASKING` |
| D32 / P6 | Rule-based masking and exclusion, no AI; the exact method was never approved | `app/filters.py` |
| D7 / P5 | After reopening: `NOT_REPLIED` with a new timer; a customer email on a resolved case waits for the Admin | `app/cases.py reopen()` |
| D16 / P2–P4 | Reviewers may assign, note, propose deadlines and close review items; only the Admin reviews deadlines, reopens, manages users; Viewers read only | `app/auth.py PERMISSIONS` |
| D24 | Simulated reminders use a separate simulated timer; the real timer never moves on a simulation | `app/outbox.py` |
| D17 | Overdue shown two ways: past a confirmed deadline, and no update for 48 hours | `config.UNRESOLVED.OVERDUE_NO_REPLY_HOURS` |
| 8.4 | An unassigned case at its reminder time creates a review item, not a reminder | `app/outbox.py tick()` |
| U2 | Open-case customer content is held and flagged at one year, not deleted | `config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT` |
| D11 | Reply format: one keyword on the first line (`REPLIED`, `IN_PROGRESS`, `RESOLVED`), REF in the subject, Case ID present; English only | `app/replies.py` |
| R14 | The company domain for the DKIM alignment check is not provided; the check fails closed until `FU_COMPANY_DOMAIN` is set | `FU_COMPANY_DOMAIN` |

**CONFIRMED decisions that this build treats as fixed** (from the specification): the 48 calendar-hour timer from
case creation (C5/R10); Sunday–Thursday 09:00–17:00 with delay to the next window (C6/C15); Admin-only deadline
review (C7); Admin reopen of the same Case ID (C13); DD/MM/YYYY display (C9); English reminders (C10); retention
one year / seven days / thirty days / seven days / thirty days (C11); the three roles Admin, Reviewer, Viewer.

---

## 8. Not built, deferred, or stubbed

| Item | Why |
| --- | --- |
| Gmail read (`followup.operations0@gmail.com`) | Code built, read-only, switched off. Not connected: needs approval, then `gmail-auth` (`docs/GMAIL.md`) |
| Real sending | Prohibited. No SMTP, no API, no code path that leaves the machine |
| n8n | Not available locally. The two jobs are plain Python and are called by the CLI or the lab |
| Claude API extraction | Deferred by the user. `ai_enabled=0`, nothing calls it |
| V4 deadline validation gate | The rule was never specified. Deadline decisions are Admin review only, and the UI says so |
| TV1 / TV2 | Real Gmail end-to-end and real reconciliation. **NOT TESTED** — reported as such everywhere |
| PostgreSQL | No server available in the build environment. SQLite only, never run on PostgreSQL |
| Real deadline reminder warnings (D9) | Depends on the missing V4 gate. Not used |
| Multi-user concurrency hardening | Single process, sequential requests. Fine for a local demo, not for production |

---

## 9. What is still needed before any real use

1. The user's decisions on the ASSUMPTION rows in section 7 (each is one line to change).
2. The real company domain for `FU_COMPANY_DOMAIN`, and the real Gmail account connected with OAuth.
3. The V4 deadline rule, written down, before any deadline reminder is enabled.
4. A real PostgreSQL instance if that is the target, with the schema ported and the suite re-run.
5. TV1 and TV2 run against the real Gmail account, with real header evidence.
6. A send-safety review before `sending_enabled` is ever set to 1.
