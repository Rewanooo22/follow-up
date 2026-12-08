"""Reminder engine and outbox state machine. SIMULATION ONLY.

There is no code in this project that can send an email. No SMTP, no Gmail API, no network. The states
approved_to_send and sending exist in the model but no function in local mode moves a row into them
(guarded by assert_no_real_sending). sent_unconfirmed and sent_confirmed are reachable only through the
synthetic scenario runner, and the rows are flagged synthetic=1 and labelled SYNTHETIC in the UI.

CONFIRMED rules used: R10/C6 (48 calendar hours), C15 (window), R11 (reminder content, manager CC),
R15 (state machine, reconcile at 2/10/30/60 minutes, never auto-resend), G4 (a simulation is not a send).
UNRESOLVED defaults used: D24 default A (separate simulated timer; the real timer never restarts on a simulation),
D9/V4 (deadline warnings: no lead times configured, so none are produced), 8.4 (unassigned case at due time).
"""
import hashlib
import secrets
from datetime import datetime, timedelta

from . import config, schedule
from .db import audit, case_event, get_setting, iso, parse_iso, tx, utcnow

STATES = ("planned", "simulated", "approved_to_send", "sending", "sent_unconfirmed", "sent_confirmed",
          "failed_safe", "needs_operator", "cancelled")
# Allowed transitions (R15 / spec 5.5). Real-send states are listed but locked in local mode.
TRANSITIONS = {
    "planned": {"simulated", "approved_to_send", "cancelled"},
    "simulated": {"cancelled", "sent_unconfirmed"},          # sent_unconfirmed only via the synthetic runner
    "approved_to_send": {"sending", "cancelled"},
    "sending": {"sent_unconfirmed", "failed_safe"},
    "sent_unconfirmed": {"sent_confirmed", "needs_operator"},
    "sent_confirmed": set(),
    "failed_safe": {"needs_operator", "cancelled"},
    "needs_operator": {"cancelled"},                          # only a human leaves needs_operator
    "cancelled": set(),
}
LOCKED_LOCAL = {"approved_to_send", "sending"}


class SendingDisabled(RuntimeError):
    pass


def assert_no_real_sending(to_state: str):
    if to_state in LOCKED_LOCAL:
        raise SendingDisabled(f"state {to_state} is disabled in local mode: no real sending exists in this build")


def transition(con, outbox_id: int, to_state: str, note: str = "", now: datetime | None = None, actor="system") -> None:
    now = now or utcnow()
    assert_no_real_sending(to_state)
    row = con.execute("SELECT state FROM outbox WHERE id=?", (outbox_id,)).fetchone()
    if row is None:
        raise ValueError("outbox row not found")
    if to_state not in TRANSITIONS[row["state"]]:
        raise ValueError(f"transition {row['state']} -> {to_state} not allowed")
    con.execute("UPDATE outbox SET state=? WHERE id=?", (to_state, outbox_id))
    con.execute("INSERT INTO outbox_events(outbox_id,ts_utc,from_state,to_state,note) VALUES (?,?,?,?,?)",
                (outbox_id, iso(now), row["state"], to_state, note))


def ref_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_ref() -> str:
    import base64
    return base64.b32encode(secrets.token_bytes(10)).decode().rstrip("=")[:16]


def compose(case, employee, manager, ref: str, snippet: str) -> tuple[str, str]:
    """R11, C10: English. Case ID, short context, clear status instructions. SYNTHETIC banner is always present."""
    subject = f"[{case['case_code']}] Follow-up needed: {case['subject'] or '(no subject)'} [REF:{ref}]"
    body = (
        "*** SIMULATION: this is a synthetic reminder and was never sent to anyone. ***\n\n"
        f"Hello {employee['name']},\n\n"
        f"Case {case['case_code']} is still open and needs your update.\n"
        f"Subject: {case['subject'] or '(no subject)'}\n"
        f"Customer message (masked excerpt): {snippet}\n\n"
        "Please reply to this email with ONE of these words on the first line:\n"
        "  REPLIED      (you answered the customer)\n"
        "  IN_PROGRESS  (you are working on it)\n"
        "  RESOLVED     (the case is finished)\n"
        "Keep the subject line as it is. Your reply must come from your own company address.\n\n"
        f"Reference: [REF:{ref}] Case ID: {case['case_code']}\n"
    )
    return subject, body


def tick(con, now: datetime | None = None) -> dict:
    """Deterministic scheduler. Creates SIMULATED reminders for cases whose next permitted send time has passed.
    Idempotent: the unique index on (case, due, kind) prevents duplicates even if tick runs twice or concurrently."""
    now = now or utcnow()
    made, unassigned = 0, 0
    cases = con.execute("SELECT * FROM cases WHERE status IN ('NOT_REPLIED','REPLIED','IN_PROGRESS')").fetchall()
    for c in cases:
        base = parse_iso(c["sim_timer_start_utc"] or c["timer_start_utc"])
        due = schedule.due_time(base)
        send_at = schedule.next_send_time(due)
        if send_at > now:
            continue
        if con.execute("SELECT 1 FROM outbox WHERE case_id=? AND due_utc=? AND kind='reminder'", (c["id"], iso(due))).fetchone():
            continue
        with tx(con):
            c2 = con.execute("SELECT * FROM cases WHERE id=?", (c["id"],)).fetchone()
            if c2["status"] == "RESOLVED":
                continue
            if c2["assigned_employee_id"] is None:
                # 8.4 UNRESOLVED: who gets a reminder for an unassigned case is not decided. Nothing is sent; a review item is raised once.
                if not con.execute("SELECT 1 FROM review_items WHERE case_id=? AND kind='reminder_due_unassigned' AND status='open'", (c["id"],)).fetchone():
                    con.execute("INSERT INTO review_items(kind,case_id,detail,created_utc) VALUES ('reminder_due_unassigned',?,?,?)",
                                (c["id"], "The 48-hour reminder time passed and no employee is assigned. No reminder is produced until someone assigns the case.", iso(now)))
                    unassigned += 1
                continue
            emp = con.execute("SELECT * FROM employees WHERE id=?", (c2["assigned_employee_id"],)).fetchone()
            mgr = con.execute("SELECT * FROM employees WHERE id=?", (emp["manager_id"],)).fetchone() if emp["manager_id"] else None
            first = con.execute("SELECT e.body FROM case_emails ce JOIN emails e ON e.id=ce.email_id WHERE ce.case_id=? ORDER BY e.id DESC LIMIT 1", (c["id"],)).fetchone()
            snippet = " ".join(((first["body"] if first and first["body"] else "") or "").split())[:240]
            token = new_ref()
            code = f"OB-{c['id']:05d}-{int(due.timestamp())}"
            msgid = f"sim-{code}@followup.local"
            subject, body = compose(c2, emp, mgr, token, snippet)
            cur = con.execute(
                "INSERT INTO outbox(outbox_code,case_id,employee_id,kind,state,message_id,subject,body,to_addr,cc_addr,due_utc,intent_utc,synthetic) "
                "VALUES (?,?,?,'reminder','planned',?,?,?,?,?,?,?,1)",
                (code, c["id"], emp["id"], msgid, subject, body, emp["email"], mgr["email"] if mgr else None, iso(due), iso(now)))
            oid = cur.lastrowid
            con.execute("INSERT INTO refs(ref_hash,case_id,employee_id,outbox_id,state,created_utc,synthetic) VALUES (?,?,?,?, 'active',?,1)",
                        (ref_hash(token), c["id"], emp["id"], oid, iso(now)))
            con.execute("INSERT INTO outbox_events(outbox_id,ts_utc,from_state,to_state,note) VALUES (?,?,NULL,'planned','intent persisted')", (oid, iso(now)))
            transition(con, oid, "simulated", "shadow mode: nothing is sent", now)
            # D24 default A: only the SIMULATED timer moves. The real timer (timer_start_utc) is untouched (G4).
            con.execute("UPDATE cases SET sim_timer_start_utc=? WHERE id=?", (iso(max(send_at, now)), c["id"]))
            case_event(con, c["id"], "reminder_simulated", "system", f"{code} for {emp['email']} (simulated, not sent)", now)
            audit(con, "system", "reminder_simulated", code, f"case={c['case_code']}", now)
            made += 1
    return {"simulated_created": made, "unassigned_flagged": unassigned}


# ---- synthetic reconciliation scenarios (R15). NOT real Gmail. TV2 has NOT been tested. ---------
SCENARIOS = {
    "found_at_2": 2, "found_at_10": 10, "found_at_30": 30, "found_at_60": 60, "never_found": None,
}


def run_synthetic_scenario(con, outbox_id: int, scenario: str, start: datetime | None = None, actor="synthetic-runner") -> dict:
    """Walk the reconcile steps against a SYNTHETIC sent index with a virtual clock. Nothing leaves the process.
    Steps: check at +2, +10, +30, +60 minutes. Found -> sent_confirmed. Not found at +60 -> needs_operator. Never resends.
    The real case timer is NOT restarted (D24 default A); only the simulated timer is."""
    if scenario not in SCENARIOS:
        raise ValueError("unknown scenario")
    start = start or utcnow()
    found_after = SCENARIOS[scenario]
    log = []
    with tx(con):
        row = con.execute("SELECT * FROM outbox WHERE id=?", (outbox_id,)).fetchone()
        if row is None or row["state"] != "simulated" or not row["synthetic"]:
            raise ValueError("only a synthetic row in state 'simulated' can enter a scenario")
        transition(con, outbox_id, "sent_unconfirmed", f"SYNTHETIC scenario {scenario}: pretend send outcome unknown", start, actor)
        con.execute("UPDATE outbox SET sent_utc=?, attempts=attempts+1 WHERE id=?", (iso(start), outbox_id))
        for step, minutes in enumerate(config.CONFIRMED.RECONCILE_MINUTES, start=1):
            at = start + timedelta(minutes=minutes)
            found = found_after is not None and found_after <= minutes
            con.execute("UPDATE outbox SET reconcile_step=?, next_reconcile_utc=? WHERE id=?", (step, iso(at), outbox_id))
            log.append({"minute": minutes, "found": found})
            con.execute("INSERT INTO outbox_events(outbox_id,ts_utc,from_state,to_state,note) VALUES (?,?,?,?,?)",
                        (outbox_id, iso(at), "sent_unconfirmed", "sent_unconfirmed", f"synthetic reconcile at +{minutes} min: {'found' if found else 'not found'}"))
            if found:
                transition(con, outbox_id, "sent_confirmed", f"SYNTHETIC match at +{minutes} min", at, actor)
                con.execute("UPDATE cases SET sim_timer_start_utc=? WHERE id=?", (iso(at), row["case_id"]))
                case_event(con, row["case_id"], "synthetic_reconciled", actor, f"{row['outbox_code']} confirmed in a SYNTHETIC scenario; real timer untouched", at)
                break
        else:
            transition(con, outbox_id, "needs_operator", "not found after 60 minutes; no automatic resend", start + timedelta(minutes=60), actor)
            if not con.execute("SELECT 1 FROM review_items WHERE kind='outbox_needs_operator' AND detail LIKE ? AND status='open'", (f"%{row['outbox_code']}%",)).fetchone():
                con.execute("INSERT INTO review_items(kind,case_id,detail,created_utc) VALUES ('outbox_needs_operator',?,?,?)",
                            (row["case_id"], f"{row['outbox_code']} reached needs_operator (synthetic). Operator for real sends is UNRESOLVED (D26).", iso(utcnow())))
        audit(con, actor, "synthetic_reconcile", row["outbox_code"], scenario)
    return {"scenario": scenario, "steps": log, "final_state": con.execute("SELECT state FROM outbox WHERE id=?", (outbox_id,)).fetchone()["state"]}


def cancel(con, outbox_id: int, actor: str, now=None):
    with tx(con):
        transition(con, outbox_id, "cancelled", "cancelled by operator", now, actor)
        con.execute("UPDATE refs SET state='revoked' WHERE outbox_id=? AND state='active'", (outbox_id,))
        audit(con, actor, "outbox_cancelled", str(outbox_id))


def kill_switch_engaged(con) -> bool:
    return get_setting(con, "kill_switch", "1") == "1"
