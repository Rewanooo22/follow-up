# Runbook: see each behaviour by hand

Sign in as `admin` (password from `python -m app.cli seed --password ...`). Everything below uses the Simulation
Lab, which feeds SYNTHETIC messages through the same code path real intake would use. Nothing here touches Gmail,
nothing is sent, and no result here is a Gmail test.

## 1. A customer email becomes a case
Simulation Lab → "Customer email": from `buyer@example.com`, mailbox `orders@acme-demo.test`, subject
`Quotation 4471 needs revised pricing`, body `Please send the revised quotation by 15/12/2026`.
Expected: result `case_created`, a new case with status `NOT_REPLIED`, and the case visible on Cases.

## 2. Masking and exclusion
* Body with `4111 1111 1111 1111` → the case exists and the card is shown masked; the digits are not in the database.
* Body with `my password is ...` → result `excluded`; no case is created; only metadata is kept (History and Audit).

## 3. The 48-hour timer and the send window
Open the case, assign it to Omar, then Simulation Lab → "Scheduler" with `hours_ahead = 40`: nothing is created.
Run it again with `200`: one simulated reminder appears in the Outbox table, in state `simulated`.
The case timeline shows `reminder_simulated`, and the real timer did not move.

## 4. Synthetic reconciliation
Simulation Lab → "Reconciliation": pick the outbox row and scenario `found_at_2`.
Expected final state `sent_confirmed`. Try `never_found`: it lands in `sent_unconfirmed`, not confirmed.

## 5. A valid employee reply
Simulation Lab → "Employee reply": pick the case, REF `valid`, sender `assigned`, keyword `REPLIED`.
Expected `reply_accepted` and the case status becomes `REPLIED`. Send it again: `reply_rejected` with `ref_used`.

## 6. An invalid reply
Same screen with sender `outsider`: `reply_rejected`, reason `sender_not_in_directory`, case unchanged.
With `kind = ooo`: `auto_reply_ignored`. With `auth = bad`: `authentication_failed`.

## 7. Deadlines
On the case page, propose a deadline with a quote and a date. It is stored as version 1, pending review.
As `reviewer`, the decide buttons are absent and the API refuses with 403 (C7).
As `admin`, confirm: version 2 appears with the approver. The screen states this is Admin review, not V4.

## 8. Resolve and reopen
Second cycle: scheduler `hours_ahead = 400`, reconciliation, then a reply with keyword `RESOLVED` → status
`RESOLVED`. As `reviewer`, reopen is refused. As `admin`, reopen: same Case ID, status `NOT_REPLIED`, new timer.

## 9. Retention
Simulation Lab → "Retention" with `days_ahead = 400`: closed-case content older than one year is purged, excluded
metadata older than seven days is purged, sessions and job logs per their rules. Open-case content is held.

## 10. Health and audit
System Health shows the safety flags: sending off, kill switch on, AI off, TV1 and TV2 not passed.
History and Audit shows logins, refusals, exclusions, reminders, replies and deadline decisions. No page can edit it.
