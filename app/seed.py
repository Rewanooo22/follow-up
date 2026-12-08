"""Synthetic demo data. Everything here is invented. Run: python -m app.cli seed"""
import secrets
from datetime import timedelta

from . import auth, config, deadlines, outbox
from .cases import assign
from .db import iso, tx, utcnow
from .synthetic import COMPANY_DOMAIN, deliver_customer_email

EMPLOYEES = [  # name, email, manager email
    ("Mona Fathy", f"manager@{COMPANY_DOMAIN}", None),
    ("Omar Saleh", f"omar@{COMPANY_DOMAIN}", f"manager@{COMPANY_DOMAIN}"),
    ("Nour Adel", f"nour@{COMPANY_DOMAIN}", f"manager@{COMPANY_DOMAIN}"),
    ("Karim Wael", f"karim@{COMPANY_DOMAIN}", f"manager@{COMPANY_DOMAIN}"),
]
MAILBOXES = {f"sales@{COMPANY_DOMAIN}": f"omar@{COMPANY_DOMAIN}", f"support@{COMPANY_DOMAIN}": f"nour@{COMPANY_DOMAIN}",
             f"orders@{COMPANY_DOMAIN}": f"karim@{COMPANY_DOMAIN}"}


def seed(con, demo_password: str | None = None) -> dict:
    """Creates synthetic employees, mailboxes, three demo users and a few synthetic cases. Returns the demo credentials."""
    now = utcnow()
    pw = demo_password or secrets.token_urlsafe(12)
    creds = {}
    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        for u, role in (("admin", "Admin"), ("reviewer", "Reviewer"), ("viewer", "Viewer")):
            auth.create_user(con, u, pw, role, "seed")
            creds[u] = pw
    with tx(con):
        ids = {}
        for name, email, mgr in EMPLOYEES:
            r = con.execute("SELECT id FROM employees WHERE email=?", (email,)).fetchone()
            if r:
                ids[email] = r["id"]
                continue
            mid = ids.get(mgr) if mgr else None
            ids[email] = con.execute("INSERT INTO employees(name,email,manager_id,is_manager,created_utc) VALUES (?,?,?,?,?)",
                                     (name, email, mid, int(mgr is None), iso(now))).lastrowid
        for box, emp in MAILBOXES.items():
            con.execute("INSERT OR IGNORE INTO source_mailboxes(address,employee_id) VALUES (?,?)", (box, ids[emp]))
    if con.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0:
        s, o, k = f"sales@{COMPANY_DOMAIN}", f"support@{COMPANY_DOMAIN}", f"orders@{COMPANY_DOMAIN}"
        r1 = deliver_customer_email(con, "buyer@example.com", s, "Quotation 4471 needs revised pricing",
                                    "Hello, please send the revised quotation 4471 by 15/12/2026. Thank you.")
        r2 = deliver_customer_email(con, "ops@client-two.example", o, "Order 9920 delivery delay",
                                    "Order 9920 has not arrived. Please advise. Card on file 4111 1111 1111 1111 should not be charged twice.")
        r3 = deliver_customer_email(con, "ceo@client-three.example", o, "Contract renewal",
                                    "We want to discuss the contract renewal next week.")
        deliver_customer_email(con, "no-reply@newsletter.example", s, "Weekly newsletter", "unsubscribe here")
        deliver_customer_email(con, "someone@example.org", o, "Account access", "my password is Hunter2Hunter2 please reset")
        # dedupe demo: same message forwarded twice (two delivery copies of one logical email)
        deliver_customer_email(con, "buyer@example.com", s, "Quotation 4471 needs revised pricing",
                               "Hello, please send the revised quotation 4471 by 15/12/2026. Thank you.",
                               message_id=r1["message_id"], provider_id="syn:dup-copy-1")
        deliver_customer_email(con, "buyer@example.com", s, "Quotation 4471 needs revised pricing",
                               "Hello, please send the revised quotation 4471 by 15/12/2026. Thank you.",
                               message_id=r1["message_id"], provider_id="syn:dup-copy-2")
        with tx(con):
            assign(con, r1["case_id"], ids[f"omar@{COMPANY_DOMAIN}"], "seed", now)
            assign(con, r2["case_id"], ids[f"karim@{COMPANY_DOMAIN}"], "seed", now)
        deadlines.propose(con, r1["case_id"], "by 15/12/2026", r1["email_id"], __import__("datetime").date(2026, 12, 15), "seed")
    return creds
