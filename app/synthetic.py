"""SYNTHETIC Gmail adapter. Builds fake messages in memory and feeds them to the intake code.
It NEVER touches a network, Gmail or Zoho. All names, addresses and numbers are invented.
Domains used: example.com (customers) and acme-demo.test (the pretend company). Card numbers are standard
public test numbers."""
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime

from . import config
from .db import utcnow
from .intake import ingest

COMPANY_DOMAIN = "acme-demo.test"
GMAIL_ACCOUNT = config.CONFIRMED.GMAIL_ACCOUNT


def build(from_addr, to, subject, body, *, cc=None, message_id=None, in_reply_to=None, references=None, date=None,
          headers: dict | None = None, auth_results: str | None = None) -> tuple[bytes, str]:
    m = EmailMessage()
    mid = message_id or f"{uuid.uuid4().hex}@synthetic.local"
    if auth_results:
        m["Authentication-Results"] = auth_results       # SIMULATED evidence, not real Gmail output
    m["From"] = from_addr
    m["To"] = ", ".join(to if isinstance(to, (list, tuple)) else [to])
    if cc:
        m["Cc"] = ", ".join(cc)
    m["Subject"] = subject
    m["Date"] = format_datetime(date or datetime.now(timezone.utc))
    m["Message-ID"] = f"<{mid}>"
    if in_reply_to:
        m["In-Reply-To"] = f"<{in_reply_to}>"
    if references:
        m["References"] = " ".join(f"<{r}>" for r in references)
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body)
    return m.as_bytes(), mid


def deliver_customer_email(con, from_addr, source_mailbox, subject, body, *, provider_id=None, **kw):
    """One delivery copy of a customer email, forwarded from a company mailbox to the Gmail account."""
    raw, mid = build(from_addr, [source_mailbox, GMAIL_ACCOUNT], subject, body, **kw)
    r = ingest(con, provider_id or f"syn:{uuid.uuid4().hex}", raw, kw.get("date"))
    r["message_id"] = mid
    return r


def good_auth(domain=COMPANY_DOMAIN) -> str:
    return f"mx.google.com; dkim=pass header.i=@{domain} header.s=sel header.b=abc; spf=pass smtp.mailfrom={domain}; dmarc=pass (p=REJECT) header.from={domain}"


def bad_auth(domain=COMPANY_DOMAIN) -> str:
    return f"mx.google.com; dkim=fail header.i=@{domain}; spf=softfail; dmarc=fail (p=REJECT) header.from={domain}"


def employee_reply(con, from_addr, subject, body, *, auth_results=None, headers=None, provider_id=None, message_id=None,
                   to=GMAIL_ACCOUNT, received_utc=None):
    """A synthetic employee reply. received_utc lets the simulation lab place the reply on its virtual clock."""
    raw, mid = build(from_addr, [to], subject, body, auth_results=auth_results, headers=headers, message_id=message_id)
    r = ingest(con, provider_id or f"syn:{uuid.uuid4().hex}", raw, received_utc=received_utc)
    r["message_id"] = mid
    return r
