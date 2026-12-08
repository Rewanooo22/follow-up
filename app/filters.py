"""In-system filter point B. Runs BEFORE anything is persisted and BEFORE any AI step.

Exclusion (R16, C17): passwords, login codes, authentication tokens, unrelated HR / irrelevant mail.
   An excluded email is never stored as a customer email. Only metadata is kept for 30 days (C11.3).
Masking (C12, C19): card numbers, bank accounts, national IDs. The value is replaced before storage.

UNRESOLVED (D32, P6): the exact method. What is here is a deterministic, rule-based DEFAULT method with no AI,
to be tested on synthetic data only. It is not an approved method. Detection rules are conservative guesses and
WILL have false negatives and false positives. Zoho-side filtering (point A) is outside this system.
UNRESOLVED (D31): order for a mixed email. Default: exclusion first.
"""
import re
from dataclasses import dataclass, field

# ---- masking ---------------------------------------------------------------------------------
CARD_RE = re.compile(r"(?<![\d])(?:\d[ -]?){13,19}(?![\d])")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b")
# Egyptian national ID: 14 digits, first digit 2 or 3 (century), then YYMMDD. Format check only.
EG_NID_RE = re.compile(r"(?<!\d)([23]\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{7})(?!\d)")
# Bank account numbers are labelled in text. Unlabelled digit runs are NOT guessed (stated limit).
ACCT_RE = re.compile(r"(?i)((?:account|acct|a/c|حساب)[\s#:no.\-]*(?:number|num|no)?[\s#:.\-]*)(\d[\d \-]{6,28}\d)")


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def iban_ok(s: str) -> bool:
    s = s.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    r = s[4:] + s[:4]
    n = "".join(str(int(c, 36)) for c in r)
    return int(n) % 97 == 1


def mask_text(text: str) -> tuple[str, dict]:
    """Return (masked_text, counts). Replacement keeps only a label, never any digits of the original."""
    counts = {"card": 0, "iban": 0, "national_id": 0, "bank_account": 0}

    def card(m):
        d = re.sub(r"\D", "", m.group(0))
        if 13 <= len(d) <= 19 and luhn_ok(d):
            counts["card"] += 1
            return "[MASKED-CARD]"
        return m.group(0)

    def iban(m):
        if iban_ok(m.group(0)):
            counts["iban"] += 1
            return "[MASKED-BANK-ACCOUNT]"
        return m.group(0)

    def nid(m):
        counts["national_id"] += 1
        return "[MASKED-NATIONAL-ID]"

    def acct(m):
        counts["bank_account"] += 1
        return m.group(1) + "[MASKED-BANK-ACCOUNT]"

    # order matters: national id (exact 14 digits) first, then card (Luhn), iban, labelled account
    out = EG_NID_RE.sub(nid, text)
    out = IBAN_RE.sub(iban, out)
    out = ACCT_RE.sub(acct, out)
    out = CARD_RE.sub(card, out)
    return out, counts


# ---- exclusion -------------------------------------------------------------------------------
@dataclass
class Exclusion:
    excluded: bool
    category: str | None = None


_PASSWORD = re.compile(r"(?i)\b(password|passcode|passwd|كلمة\s*(?:ال)?مرور)\s*(?:is|was|:|=)\s*\S+")
_LOGIN_CODE = re.compile(r"(?i)\b(verification code|login code|one[- ]time (?:code|password)|otp|security code|رمز التحقق)\b[^\n]{0,40}?\b\d{4,8}\b")
_TOKEN = re.compile(r"(?i)\b(api[_ -]?key|access[_ -]?token|bearer\s+[a-z0-9._-]{16,}|secret[_ -]?key|auth(?:entication)?[_ -]?token)\b\s*[:=]?\s*[A-Za-z0-9._\-]{12,}|\bgh[pousr]_[A-Za-z0-9]{20,}\b|\bAKIA[0-9A-Z]{16}\b|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b")
_HR = re.compile(r"(?i)\b(payroll|salary slip|resignation|job application|curriculum vitae|performance review|disciplinary|leave request|recruitment)\b")
_IRRELEVANT_SENDER = re.compile(r"(?i)^(no-?reply|noreply|newsletter|mailer-daemon|postmaster)@")
_IRRELEVANT_SUBJ = re.compile(r"(?i)\b(unsubscribe|newsletter|out of office|automatic reply|delivery status notification|undeliverable)\b")


def check_exclusion(from_addr: str, subject: str, body: str) -> Exclusion:
    """Deterministic categories only. UNRESOLVED (P6): the real category list, and the HR rule, need approval."""
    text = f"{subject}\n{body}"
    if _PASSWORD.search(text):
        return Exclusion(True, "password")
    if _LOGIN_CODE.search(text):
        return Exclusion(True, "login_code")
    if _TOKEN.search(text):
        return Exclusion(True, "authentication_token")
    if _HR.search(text):
        return Exclusion(True, "unrelated_hr")
    if _IRRELEVANT_SENDER.search(from_addr or "") or _IRRELEVANT_SUBJ.search(subject or ""):
        return Exclusion(True, "irrelevant")
    return Exclusion(False)


@dataclass
class FilterResult:
    excluded: bool
    category: str | None
    subject: str
    body: str
    counts: dict = field(default_factory=dict)
    had_sensitive_to_mask: bool = False


def apply_filter(from_addr: str, subject: str, body: str, exclusion_first: bool = True) -> FilterResult:
    """Point B. Returns masked text if kept. Original values are not returned or kept by this function."""
    if exclusion_first:
        ex = check_exclusion(from_addr, subject, body)
        if ex.excluded:
            return FilterResult(True, ex.category, "", "")
    s, c1 = mask_text(subject or "")
    b, c2 = mask_text(body or "")
    counts = {k: c1[k] + c2[k] for k in c1}
    if not exclusion_first:
        # alternative D31 option B: mask-then-keep, then exclusion on the masked text
        ex = check_exclusion(from_addr, s, b)
        if ex.excluded:
            return FilterResult(True, ex.category, "", "")
    return FilterResult(False, None, s, b, counts, any(counts.values()))
