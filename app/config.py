"""Configuration. Every value is labelled with its status in the specification v0.4.

CONFIRMED  = fixed behaviour, stated by Rory (spec ids in comments). Not meant to be changed.
UNRESOLVED = a default only. The spec leaves the decision open (decision id shown).
              It is configurable and must NOT be read as decided.
"""
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Confirmed:
    # C6 / R10: 48 calendar hours
    FOLLOWUP_INTERVAL_HOURS: int = 48
    # C4 / C5 / C15: Sunday to Thursday, 09:00 to 17:00 (python weekday: Mon=0 ... Sun=6)
    SEND_WEEKDAYS: tuple = (6, 0, 1, 2, 3)  # Sun, Mon, Tue, Wed, Thu
    SEND_START_HOUR: int = 9
    SEND_END_HOUR: int = 17
    # C8: default time for date-only deadlines
    DATE_ONLY_DEADLINE_HOUR: int = 9
    # C9: display format
    DATE_FORMAT: str = "%d/%m/%Y"
    DATETIME_FORMAT: str = "%d/%m/%Y %H:%M"
    # C10: reminder language
    REMINDER_LANGUAGE: str = "en"
    # C11: retention
    RETAIN_CUSTOMER_EMAIL_DAYS: int = 365      # C11.1 from received timestamp
    RETAIN_OUTGOING_CONTENT_DAYS: int = 7      # C11.2
    RETAIN_EXCLUDED_METADATA_DAYS: int = 30    # C11.3
    RETAIN_JOB_LOG_DAYS: int = 7               # C11.4
    RETAIN_BACKUP_DAYS: int = 30               # C11.5
    # C11.6: metadata and audit records are preserved (no deletion implemented; U1 unknown)
    # R15: reconcile unknown outcomes at these minutes, then needs_operator
    RECONCILE_MINUTES: tuple = (2, 10, 30, 60)
    # R19: budget (display and state only; AI is deferred)
    BUDGET_MAX_USD: float = 20.0
    BUDGET_ALERTS_USD: tuple = (10.0, 15.0)
    BUDGET_STOP_NONESSENTIAL_USD: float = 18.0
    # C16: roles
    ROLES: tuple = ("Admin", "Reviewer", "Viewer")
    # R9 statuses
    STATUSES: tuple = ("NOT_REPLIED", "REPLIED", "IN_PROGRESS", "RESOLVED")
    # C1
    GMAIL_ACCOUNT: str = "followup.operations0@gmail.com"


CONFIRMED = Confirmed()


@dataclass
class Unresolved:
    """Defaults for open decisions. Override with environment variables or the settings table."""
    # D27 / P1: timezone of the schedule and the 09:00 default. UNRESOLVED.
    TIMEZONE: str = field(default_factory=lambda: os.environ.get("FU_TIMEZONE", "Africa/Cairo"))
    # D27: holiday list (ISO dates). UNRESOLVED. Empty = no holidays configured.
    HOLIDAYS: tuple = ()
    # C2 / C3 / P7: manual assignment is the default. Auto assignment by mailbox stays OFF.
    ASSIGN_BY_MAILBOX_AUTO: bool = False
    # D31: exclusion first on an email in both categories. UNRESOLVED (proposed only).
    EXCLUSION_BEFORE_MASKING: bool = True
    # D11: reply format. UNRESOLVED default: keyword on first non-empty line, REF in subject or body.
    ACCEPT_ARABIC_KEYWORDS: bool = False
    # R14 needs a company domain to check DKIM alignment. UNRESOLVED (company domain not provided).
    COMPANY_DOMAIN: str = field(default_factory=lambda: os.environ.get("FU_COMPANY_DOMAIN", ""))
    # U2: what to do with an open case at the one-year point. UNRESOLVED. Default: hold content, warn.
    PURGE_OPEN_CASE_CONTENT: bool = False
    # D13: reassignment is manual by Admin/Reviewer-with-permission. UNRESOLVED (who may). Default: Admin only.
    REASSIGN_ROLES: tuple = ("Admin",)
    # D16 / P2: Reviewer permissions. UNRESOLVED default: work the review queue and assign; no deadline review (C7).
    REVIEWER_CAN_ASSIGN: bool = True
    # D17: overdue definition. UNRESOLVED default C: show both separately.
    OVERDUE_NO_REPLY_HOURS: int = 48
    # D9: deadline warning lead times. UNRESOLVED and deferred (V4 gate missing). Not used.
    DEADLINE_WARNING_HOURS: tuple = ()
    # D24: shadow mode keeps a separate simulated timer. UNRESOLVED default A.
    SHADOW_MODE: bool = True


UNRESOLVED = Unresolved()

DB_PATH = os.environ.get("FU_DB", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "followup.db"))
OUTBOX_DIR = os.environ.get("FU_OUTBOX_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "outbox_files"))
