"""Gmail setup and diagnosis. Read-only, gated by FU_GMAIL_ENABLED=1 (see mailsource.py and docs/GMAIL.md).

authorize()  one-time OAuth consent for the gmail.readonly scope; stores the token file (chmod 600) and records who
             approved the connection.
diagnose()   TV1 evidence: looks at recent messages and reports, per message, how intake WOULD route it and what
             authentication evidence Gmail recorded. Writes nothing to the database and prints no subject, body or
             sender local part.
"""
import os
from email import message_from_bytes, policy

from . import config
from .db import audit, set_setting, tx
from .filters import check_exclusion
from .intake import REF_PATTERN, parse
from .mailsource import SCOPE, GmailSource, NotConnected, gmail_enabled, token_path
from .replies import aligned, parse_auth_results


def _write_private(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def authorize(con, client_secrets: str, approved_by: str, port: int = 8765, env=os.environ, flow_factory=None, session_factory=None) -> str:
    """Run the consent flow, keep the token only if it is read-only and belongs to the confirmed account."""
    if not gmail_enabled(env):
        raise NotConnected("set FU_GMAIL_ENABLED=1 first (Phase 2 needs Rory's approval)")
    approved_by = (approved_by or "").strip()
    if len(approved_by) < 3:
        raise NotConnected("--approved-by is required: who approved connecting Gmail, and when (it is recorded in the audit log)")
    if flow_factory is None:
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow_factory = lambda: InstalledAppFlow.from_client_secrets_file(client_secrets, scopes=[SCOPE])  # noqa: E731
    flow = flow_factory()
    creds = flow.run_local_server(
        host="localhost", bind_addr="127.0.0.1", port=port, open_browser=False,
        authorization_prompt_message=("Open this URL in a browser and sign in as the follow-up Gmail account.\n"
                                      f"(On a server: first run  ssh -L {port}:localhost:{port} <server>  from your own computer.)\n\n{{url}}\n"),
        success_message="Gmail read-only access granted. You can close this tab.")
    granted = set(getattr(creds, "granted_scopes", None) or creds.scopes or [])
    if granted != {SCOPE}:
        raise NotConnected(f"Google granted {sorted(granted)}; only gmail.readonly is accepted. Nothing was saved.")
    if session_factory is None:
        from google.auth.transport.requests import AuthorizedSession
        session_factory = AuthorizedSession
    account = GmailSource(con, session=session_factory(creds), env=env).check_account()   # raises on the wrong account
    path = token_path(env)
    _write_private(path, creds.to_json())
    with tx(con):
        set_setting(con, "gmail_approved_by", approved_by[:200], actor="cli:gmail-auth")
        audit(con, "cli:gmail-auth", "gmail_authorized", account, f"scope=gmail.readonly approved_by={approved_by[:200]}")
    return account


def _route(con, p) -> str:
    """The branch intake.ingest() would take, without writing anything."""
    if p["from_count"] != 1:
        return "invalid_sender"
    emp = con.execute("SELECT 1 FROM employees WHERE lower(email)=? AND active=1", (p["from_addr"],)).fetchone()
    reply = REF_PATTERN.search(p["subject"]) or REF_PATTERN.search(p["body"]) or \
        con.execute("SELECT 1 FROM outbox WHERE message_id=?", (p["in_reply_to"],)).fetchone()
    if emp or reply:
        return "reply_candidate"
    ex = check_exclusion(p["from_addr"], p["subject"], p["body"])
    return f"excluded:{ex.category}" if ex.excluded else "customer_email"


def diagnose(con, source: GmailSource, limit: int = 20) -> dict:
    company = (config.UNRESOLVED.COMPANY_DOMAIN or "").lower()
    rows = []
    for mid in source.list_ids(limit=limit)[:limit]:
        got = source.get_raw(mid)
        if got is None:
            continue
        raw, received = got
        p = parse(raw)
        msg = message_from_bytes(raw, policy=policy.default)
        ar = parse_auth_results(msg)
        dom = p["from_addr"].split("@")[-1] if p["from_addr"] else ""
        boxes = [a for a in p["to"] + p["cc"] if con.execute("SELECT 1 FROM source_mailboxes WHERE address=?", (a,)).fetchone()]
        rows.append({
            "gmail_id": mid, "received_utc": received.strftime("%Y-%m-%dT%H:%M:%SZ"), "from_domain": dom,
            "from_count": p["from_count"], "route": _route(con, p), "source_mailbox_matched": bool(boxes),
            "auth_results_found": bool(ar.get("found")), "dkim": ar.get("dkim"), "dmarc": ar.get("dmarc"),
            "dkim_domain": ar.get("dkim_domain"),
            "auth_would_pass": bool(ar.get("found") and ar.get("dkim") == "pass" and ar.get("dmarc") == "pass"
                                    and aligned(ar.get("dkim_domain"), company) and aligned(dom, company)),
        })
    company_rows = [r for r in rows if company and aligned(r["from_domain"], company)]
    summary = {
        "messages_checked": len(rows),
        "routes": {k: sum(r["route"] == k for r in rows) for k in sorted({r["route"] for r in rows})},
        "company_domain": company or "(FU_COMPANY_DOMAIN not set)",
        "from_company_domain": len(company_rows),
        "company_with_auth_results": sum(r["auth_results_found"] for r in company_rows),
        "company_auth_would_pass": sum(r["auth_would_pass"] for r in company_rows),
        "customer_mail_with_source_mailbox": sum(r["source_mailbox_matched"] for r in rows if r["route"] == "customer_email"),
    }
    summary["tv1_note"] = (
        "TV1 evidence only, decided by a person: employee replies must show auth_would_pass=true. "
        f"Here {summary['company_auth_would_pass']} of {summary['from_company_domain']} messages from the company domain would pass.")
    return {"summary": summary, "messages": rows}
