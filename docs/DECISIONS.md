# Decision register

Two kinds of entry only:

* **CONFIRMED** — the user stated it. It is not reopened here. It is implemented as written.
* **ASSUMPTION — NOT USER-CONFIRMED** — the decision is still open, so this build picked a safe default to keep
  moving. Each row names the default in force, where to change it, and whether changing it is reversible.

Nothing in this file promotes an assumption to confirmed. Where the specification left a decision open, it stays
open here, and the Settings page shows the same list to anyone using the system.

Provenance of the CONFIRMED rows: the decision table in the specification v0.4 (section 3.2), which records the
user's own messages S1, S4, S5 and S6. Provenance of every ASSUMPTION row: chosen in this build, not agreed with
the user.

---

## 1. CONFIRMED decisions implemented as stated

| ID | Decision | Where it lives |
| --- | --- | --- |
| C1 | Gmail account is `followup.operations0@gmail.com`, a personal Gmail account | `config.CONFIRMED.GMAIL_ACCOUNT` (display only; not connected) |
| C2 | Manual assignment is the default | `cases.assign()`, no auto-assign path is on |
| C3 | No automatic assignment by customer domain or keywords | nothing in the codebase infers an assignee from content |
| C4 | Working days Sunday to Thursday | `schedule.WORKDAYS` |
| C5 | Working hours 09:00 to 17:00 | `schedule.START_HOUR`, `schedule.END_HOUR` |
| C6 / R10 | Follow-up interval is 48 **calendar** hours | `schedule.due_time()` |
| C7 | Deadline reviewer: Admin only | `auth.PERMISSIONS["review_deadline"]`, `deadlines.decide()` re-checks the role |
| C8 | Date-only deadlines default to 09:00 | `schedule.default_deadline_time()` |
| C9 | Dates display as DD/MM/YYYY | `db.fmt_local()`, every template |
| C10 | Reminders are in English | `outbox.compose()` |
| C11 | Retention: one year for customer content, seven days for excluded metadata, thirty days for job logs, seven days for backups, thirty days for sessions and login attempts | `retention.run()` |
| C12 | Mask card numbers, bank accounts and national IDs. Masking is not exclusion | `filters.mask()` |
| C13 | Only the Admin decides whether to reopen the same Case ID | `cases.reopen()`, `auth.PERMISSIONS["reopen_case"]` |
| C14 | Phase 1 uses synthetic data only and needs no Gmail credentials | this whole build |
| C15 | Sending window Sun–Thu 09:00–17:00; a reminder due outside it is delayed to the next window; the 48-hour interval stays calendar time | `schedule.next_send_time()` |
| C16 | Roles are Admin, Reviewer, Viewer; deadline review is Admin only | `config.CONFIRMED.ROLES`, `auth.PERMISSIONS` |
| C17 | Passwords, login codes, tokens, HR and irrelevant messages follow the exclusion rules; they are not masked | `filters.apply_filter()` |
| C18 | DKIM/DMARC feasibility and Gmail Sent reconciliation are gates before Phase 3 and are not assumed feasible | TV1/TV2 reported NOT TESTED. `app.cli gmail-diagnose` collects TV1 evidence once Gmail is connected; it does not mark TV1 as passed |
| C19 | Masking before storage and before any AI step is mandatory. **The exact masking method still REQUIRES APPROVAL** | `filters.mask()` implements the proposed rule-based method, labelled as an assumption below |
| C20 | The Gmail account exists and is not connected; no OAuth, no API connection, no new accounts | Still true: the read-only Gmail code exists but is off (`FU_GMAIL_ENABLED=0`) and holds no token. Connecting requires `gmail-auth --approved-by`, which records the approval (`docs/GMAIL.md`) |

---

## 2. ASSUMPTIONS IN FORCE — NOT USER-CONFIRMED

| ID | Assumption in force | Why this default | Reversible? | Where to change it |
| --- | --- | --- | --- | --- |
| D27 / P1 | Timezone `Africa/Cairo`; no public holidays configured | The user's own timezone; the spec says only the timezone and holiday list are unresolved | Yes, one setting | `FU_TIMEZONE`, `config.UNRESOLVED.HOLIDAYS` |
| C2 / C3 / P7 | Automatic assignment by source mailbox exists but is OFF | Manual assignment is CONFIRMED as the default; auto stays opt-in | Yes, one flag | `config.UNRESOLVED.ASSIGN_BY_MAILBOX_AUTO` |
| D31 | An email matching both masking and exclusion is EXCLUDED (exclusion first) | The spec's own recommendation: exclusion keeps less of the email | Yes; the alternative (mask then keep) would need specifying | `config.UNRESOLVED.EXCLUSION_BEFORE_MASKING` |
| D32 / P6 / C19 | Rule-based detection and masking (Luhn-validated card numbers, IBAN pattern, 14-digit national ID, labelled account numbers); no AI | C19 requires masking but leaves the method REQUIRES APPROVAL; a rule-based method keeps the build offline and auditable | Yes, `filters.mask()` is one module | `app/filters.py` |
| D7 / P5 | After reopening: status `NOT_REPLIED`, new timer, active REFs revoked. A customer email on a RESOLVED case raises a review item and waits for the Admin | C13 fixes who decides; the mechanics were left open. This is the least destructive reading | Yes | `cases.reopen()`, `outbox` review item |
| D16 / P2–P4 | Reviewer may assign, note, propose deadlines, close review items. Admin alone reviews deadlines, reopens, manages users, runs the lab. Viewer reads only | Conservative split that never gives a Reviewer an Admin-only power | Yes, one matrix | `auth.PERMISSIONS`, `config.UNRESOLVED.REVIEWER_CAN_ASSIGN` |
| D24 | Simulated reminders keep a separate simulated timer; the real timer never moves on a simulation | Prevents a simulation from silently changing real follow-up timing | Yes | `app/outbox.py` |
| D17 | Overdue is shown two ways: past a confirmed deadline, and no update for 48 hours | The spec left the overdue definition open; showing both loses nothing | Yes | `config.UNRESOLVED.OVERDUE_NO_REPLY_HOURS` |
| 8.4 | An unassigned case at its reminder time creates a review item and no reminder | Nobody has decided who gets a reminder for an unassigned case | Yes | `outbox.tick()` |
| U2 | Customer content on an open case is not deleted at one year; it is held and flagged | Deleting live case content is irreversible, holding it is not | Yes | `config.UNRESOLVED.PURGE_OPEN_CASE_CONTENT` |
| D11 | Reply format: one keyword (`REPLIED`, `IN_PROGRESS`, `RESOLVED`) on the first line, REF in the subject, Case ID in the body, English only | The spec fixes the keywords and the REF mechanism, not the exact layout | Yes | `app/replies.py` |
| R14 | Company domain for the DKIM alignment check comes from `FU_COMPANY_DOMAIN`; the check fails closed when it is empty | The real company domain was never provided | Yes | `FU_COMPANY_DOMAIN` |

---

## 3. Deferred or not implemented

| Item | Status | Note |
| --- | --- | --- |
| V4 deadline validation gate | **DEFERRED** | The rule was never specified. The build records deadline decisions as Admin review and says so on screen. No deadline reminder depends on it |
| D9 deadline warning lead times | **DEFERRED** | Depends on V4 |
| Claude API extraction | **DEFERRED** | No key, no credits, not called. `ai_enabled=0` |
| Gmail read-only connection | **BUILT, NOT CONNECTED** | `mailsource.GmailSource`, `gmail_tools.py`. Off by default; tested against a fake API only. Needs OAuth and separate approval (C14, C20) |
| Real sending | **NOT BUILT** | Prohibited in the build brief. Locked states, kill switch on |
| TV1 real Gmail test | **NOT TESTED** | No Gmail connection exists |
| TV2 real reconciliation test | **NOT TESTED** | Only the synthetic reconciliation runner exists |
| PostgreSQL | **NOT TESTED** | No server available; the schema is SQLite |
| n8n | **REPLACED** | Two plain Python jobs instead of workflows |

---

## 4. What each assumption changes if the user decides differently

* **Timezone / holidays** — every send window and every displayed time shifts. The timer maths is already written
  against a timezone object, so only the value changes.
* **Auto-assignment on** — a case whose source mailbox maps to an employee is assigned at creation instead of
  waiting for a human. This removes the "unassigned" review item for those cases.
* **Exclusion vs masking order** — flipping it means an email that matches both is masked and kept instead of
  dropped. That is the weaker privacy option and would need the user's explicit wording.
* **Masking method** — any approved method replaces one function. Nothing else in the system sees raw values.
* **Reopen mechanics** — status after reopening, whether the timer restarts, whether old REFs are revoked.
* **Reviewer permissions** — one matrix, one switch. Nothing else checks roles.
* **Overdue definition** — a display rule only; no data changes.
* **Unassigned reminder** — either keep raising a review item, or nominate a fallback recipient (a manager, a queue
  owner) and send to that.
* **One-year handling of open cases** — the only irreversible choice in this table. Deleting content cannot be
  undone, so the default holds it.
* **Reply layout** — a parser change. The REF and keyword vocabulary is CONFIRMED and does not change.
* **Company domain** — set it and the DKIM alignment check starts accepting genuine employee replies from that
  domain. Until then every real reply would be rejected as `authentication_failed`, which is the safe direction.
