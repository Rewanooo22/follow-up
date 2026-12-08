"""Employee reply validation (R14). Checks run in a FIXED order; each result is stored; the final accept
decision and REF consumption happen in ONE transaction, so two simultaneous replies cannot both count.

SIMULATION NOTE: the authentication evidence used here is read from an Authentication-Results header written into
SYNTHETIC test messages. It is simulated input. It is NOT a real Gmail verification. TV1 (whether real Gmail
records this evidence and the API exposes it) has NOT been tested and is reported as NOT PASSED / NOT TESTED.
The company domain is UNRESOLVED; with no domain configured the authentication check fails closed.
"""
import json
import re
from datetime import datetime

from . import config
from .cases import RuleError, apply_status
from .db import audit, iso, tx, utcnow, case_event
from .intake import CASE_PATTERN, REF_PATTERN, body_text
from .outbox import ref_hash

KEYWORDS = ("REPLIED", "IN_PROGRESS", "RESOLVED")


def parse_auth_results(msg, trusted_host="mx.google.com") -> dict:
    """Only the TOPMOST Authentication-Results header whose authserv-id is mx.google.com counts (spec 8.2.1).
    Any other Authentication-Results line is ignored because a sender can insert fake ones."""
    for name, val in msg.items():          # items() keeps header order, topmost first
        if name.lower() == "authentication-results":
            v = " ".join(str(val).split())
            host = v.split(";")[0].strip().lower()
            if host != trusted_host:
                return {"found": False, "reason": "topmost Authentication-Results is not from mx.google.com"}
            dm = re.search(r"dmarc=(\w+)", v, re.I)
            dm = re.search(r"dmarc=(\w+)", v, re.I)
            dk = re.search(r"dkim=(\w+)", v, re.I)
            # signing domain: header.d=domain, or header.i=@domain / user@domain (Gmail usually writes header.i)
            dd = re.search(r"header\.d=([\w.\-]+)", v, re.I) or re.search(r"header\.i=@?(?:[\w.\-]*@)?([\w.\-]+)", v, re.I)
            return {"found": True, "dmarc": dm.group(1).lower() if dm else None,
                    "dkim": dk.group(1).lower() if dk else None, "dkim_domain": dd.group(1).lower() if dd else ""}
    return {"found": False, "reason": "no Authentication-Results header"}


def aligned(domain: str, company: str) -> bool:
    domain, company = (domain or "").lower(), (company or "").lower()
    return bool(company) and (domain == company or domain.endswith("." + company))


def _is_auto(msg, subject: str) -> bool:
    auto = (msg.get("Auto-Submitted") or "").lower()
    if auto and auto != "no":
        return True
    if (msg.get("Precedence") or "").lower() in ("bulk", "auto_reply", "junk"):
        return True
    if msg.get("X-Autoreply") or msg.get("X-Autorespond") or msg.get("X-Auto-Response-Suppress"):
        return True
    return bool(re.search(r"(?i)\b(out of office|automatic reply|auto[- ]?reply|autoreply|away from)\b", subject or ""))


def _is_forward(msg, subject: str, body: str) -> bool:
    if any(msg.get(h) for h in ("Resent-From", "Resent-To", "Resent-Date", "X-Forwarded-For", "X-Forwarded-To", "X-Forwarded-Message-Id")):
        return True
    if re.match(r"(?i)^\s*(fwd?|fw)\s*:", subject or ""):
        return True
    return bool(re.search(r"(?im)^-{3,}\s*forwarded message\s*-{3,}", body or ""))


def first_keyword(body: str) -> str | None:
    for line in body.splitlines():
        t = line.strip()
        if not t or t.startswith(">"):
            continue
        t = re.sub(r"[^A-Za-z_ ]", "", t).strip().upper().replace(" ", "_")
        return t if t in KEYWORDS + ("NOT_REPLIED",) else None
    return None


def handle_reply(con, p: dict, raw: bytes, received_utc: datetime, provider_id: str, now: datetime | None = None) -> dict:
    now = now or utcnow()
    msg = p["msg"]
    mid = p["message_id"] or provider_id
    checks: list[dict] = []
    state = {"case": None, "ref": None, "emp": None, "keyword": None}

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    def finish(accepted: bool, reason: str, case_id=None, applied=None):
        con.execute(
            "INSERT INTO replies(message_id,from_addr,case_id,accepted,reason,checks_json,status_applied,received_utc,created_utc,simulated) VALUES (?,?,?,?,?,?,?,?,?,1)",
            (mid, p["from_addr"], case_id, int(accepted), reason, json.dumps(checks), applied, iso(received_utc), iso(now)))
        audit(con, "system", "reply_accepted" if accepted else "reply_rejected", mid, reason, now)
        if case_id is not None:
            # the case timeline must show rejected replies too, otherwise a reviewer cannot see that one was tried
            case_event(con, case_id, "reply_accepted" if accepted else "reply_rejected", p["from_addr"], reason, now)
        return {"result": "reply_accepted" if accepted else "reply_rejected", "reason": reason, "case_id": case_id, "checks": checks}

    with tx(con):
        # 0. already processed
        if con.execute("SELECT 1 FROM replies WHERE message_id=?", (mid,)).fetchone():
            return {"result": "already_processed"}
        subj, body = p["subject"], p["body"]
        # 1. approved directory + exact address match
        emp = con.execute("SELECT * FROM employees WHERE lower(email)=? AND active=1", (p["from_addr"],)).fetchone()
        if not check("directory_exact_address", emp is not None, p["from_addr"]):
            return finish(False, "sender_not_in_directory")
        state["emp"] = emp
        # 2. auto replies and out of office are ignored
        if not check("not_auto_reply", not _is_auto(msg, subj)):
            return finish(False, "auto_reply_ignored")
        # 3. direct delivery, never a forward
        if not check("direct_delivery_not_forward", not _is_forward(msg, subj, body)):
            return finish(False, "forwarded_message_rejected")
        # 4. authentication evidence (SIMULATED input; see module note)
        ar = parse_auth_results(msg)
        company = config.UNRESOLVED.COMPANY_DOMAIN
        if not company:
            check("authentication_evidence_simulated", False, "company domain not configured (UNRESOLVED); fails closed")
            return finish(False, "company_domain_not_configured")
        from_domain = p["from_addr"].split("@")[-1]
        ok = (ar.get("found") and ar.get("dmarc") == "pass" and ar.get("dkim") == "pass"
              and aligned(ar.get("dkim_domain"), company) and aligned(from_domain, company))
        if not check("authentication_evidence_simulated", ok, json.dumps(ar)):
            return finish(False, "authentication_failed")
        # 5. REF present and known
        m = REF_PATTERN.search(subj) or REF_PATTERN.search(body)
        ref = con.execute("SELECT * FROM refs WHERE ref_hash=?", (ref_hash(m.group(1)),)).fetchone() if m else None
        if not check("ref_valid", ref is not None and ref["state"] == "active",
                     "missing" if not m else ("unknown" if ref is None else ref["state"])):
            return finish(False, "ref_missing_or_invalid" if ref is None else f"ref_{ref['state']}", ref["case_id"] if ref else None)
        # 6. REF bound to this case and this recipient
        if not check("ref_recipient_bound", ref["employee_id"] == emp["id"]):
            return finish(False, "ref_bound_to_another_recipient", ref["case_id"])
        case = con.execute("SELECT * FROM cases WHERE id=?", (ref["case_id"],)).fetchone()
        # 7. current assignment
        if not check("current_assignment", case["assigned_employee_id"] == emp["id"]):
            return finish(False, "not_current_assignee", case["id"])
        # 8. Case ID matches (present and equal)
        codes = set(CASE_PATTERN.findall(subj + "\n" + body))
        if not check("case_id_matches", codes == {case["case_code"]}, ",".join(sorted(codes)) or "none"):
            return finish(False, "case_id_mismatch", case["id"])
        # 9. a reminder exists for this REF and it is (synthetically) sent and confirmed
        ob = con.execute("SELECT state FROM outbox WHERE id=?", (ref["outbox_id"],)).fetchone()
        if not check("reminder_sent_and_confirmed", ob is not None and ob["state"] == "sent_confirmed", ob["state"] if ob else "none"):
            return finish(False, "no_confirmed_reminder", case["id"])
        # 10. case still open
        if not check("case_open", case["status"] != "RESOLVED"):
            return finish(False, "case_already_resolved", case["id"])
        # 11. keyword
        kw = first_keyword(body)
        if not check("status_keyword", kw in KEYWORDS, kw or "none"):
            return finish(False, "invalid_status_keyword", case["id"])
        # 12. accept: consume REF and apply status in the same transaction
        upd = con.execute("UPDATE refs SET state='used', used_utc=? WHERE id=? AND state='active'", (iso(now), ref["id"])).rowcount
        if not check("ref_consumed_once", upd == 1):
            return finish(False, "ref_already_used", case["id"])
        apply_status(con, case["id"], kw, f"employee:{emp['email']}", now)
        return finish(True, "accepted", case["id"], kw)
