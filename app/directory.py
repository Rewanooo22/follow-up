"""Employee directory and source mailboxes: the people whose replies can update a case, and the company mailboxes that
forward customer mail. Until now only the demo `seed` filled these tables; a real deployment fills them here.
Every change is audited. Employees are deactivated, never deleted (cases and replies refer to them)."""
from .cases import RuleError
from .db import audit, iso, tx, utcnow


def _email(v: str) -> str:
    v = (v or "").strip().lower()
    local, _, domain = v.partition("@")
    if not local or "." not in domain or " " in v or v.count("@") != 1:
        raise RuleError(f"not an email address: {v!r}")
    return v


def _find(con, email: str):
    r = con.execute("SELECT * FROM employees WHERE email=?", (_email(email),)).fetchone()
    if r is None:
        raise RuleError(f"no employee with address {email}")
    return r


def add_employee(con, name: str, email: str, manager_email: str | None = None, is_manager: bool = False, actor: str = "cli") -> int:
    name, email = (name or "").strip(), _email(email)
    if not name:
        raise RuleError("a name is required")
    with tx(con):
        if con.execute("SELECT 1 FROM employees WHERE email=?", (email,)).fetchone():
            raise RuleError(f"{email} is already in the directory")
        mgr = _find(con, manager_email)["id"] if manager_email else None
        eid = con.execute("INSERT INTO employees(name,email,manager_id,is_manager,active,created_utc) VALUES (?,?,?,?,1,?)",
                          (name, email, mgr, int(is_manager), iso(utcnow()))).lastrowid
        audit(con, actor, "employee_added", email, f"manager={manager_email or '-'}")
    return eid


def set_active(con, email: str, active: bool, actor: str = "cli") -> None:
    with tx(con):
        e = _find(con, email)
        con.execute("UPDATE employees SET active=? WHERE id=?", (int(active), e["id"]))
        if not active:
            # a reminder code held by someone who left must not be usable any more
            con.execute("UPDATE refs SET state='revoked' WHERE employee_id=? AND state='active'", (e["id"],))
        audit(con, actor, "employee_active_changed", e["email"], f"active={int(active)}")


def add_mailbox(con, address: str, employee_email: str, actor: str = "cli") -> None:
    address = _email(address)
    with tx(con):
        e = _find(con, employee_email)
        con.execute("INSERT INTO source_mailboxes(address,employee_id) VALUES (?,?) ON CONFLICT(address) DO UPDATE SET employee_id=excluded.employee_id",
                    (address, e["id"]))
        audit(con, actor, "source_mailbox_set", address, f"employee={e['email']}")


def listing(con) -> dict:
    return {
        "employees": [dict(r) for r in con.execute(
            "SELECT e.name, e.email, m.email manager, e.is_manager, e.active FROM employees e LEFT JOIN employees m ON m.id=e.manager_id ORDER BY e.name")],
        "mailboxes": [dict(r) for r in con.execute(
            "SELECT s.address, e.email employee FROM source_mailboxes s JOIN employees e ON e.id=s.employee_id ORDER BY s.address")],
    }
