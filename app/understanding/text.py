"""Normalisation, language detection, quoted-history and forward detection. Deterministic, no model."""
from __future__ import annotations
import re
import unicodedata

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_DIAC = re.compile("[\u064B-\u065F\u0670\u0640]")  # tashkeel + tatweel


def normalize(s: str) -> str:
    """NFKC, Arabic-Indic digits to ASCII, strip tashkeel/tatweel, unify alef/yaa/taa-marbuta variants for matching."""
    s = unicodedata.normalize("NFKC", s or "").translate(_AR_DIGITS)
    s = _DIAC.sub("", s)
    return s


def match_form(s: str) -> str:
    """Aggressive form used only for MATCHING (never shown): alef variants, yaa, taa marbuta, lowercase."""
    s = normalize(s).lower()
    return s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي").replace("ة", "ه")


_AR = re.compile(r"[\u0600-\u06FF]")
_LAT = re.compile(r"[A-Za-z]")


def language(s: str) -> str:
    ar, lat = len(_AR.findall(s)), len(_LAT.findall(s))
    tot = ar + lat
    if tot < 8:
        return "unknown"
    r = ar / tot
    if r > 0.85:
        return "ar"
    if r < 0.15:
        return "en"
    return "mixed"


def sentences(s: str) -> list[str]:
    parts = re.split(r"(?<=[.!?؟۔])\s+|\n+", s)
    return [p.strip() for p in parts if p and p.strip()]


# ---- quoted history and forwards -------------------------------------------------------------
_REPLY_HDR = [
    re.compile(r"^\s*On .{5,200}?wrote:\s*$", re.I),
    re.compile(r"^\s*Le .{5,200}? a écrit\s*:\s*$", re.I),
    re.compile(r"^\s*(في|بتاريخ|يوم)\s.{3,200}(كتب|كتبت|أرسل|ارسل)[^\n]{0,60}:\s*$"),
    re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}\s*$", re.I),
    re.compile(r"^\s*-{2,}\s*(الرسالة الأصلية|رسالة أصلية)\s*-{2,}\s*$"),
    re.compile(r"^\s*_{5,}\s*$"),
]
_HDR_BLOCK = re.compile(r"^\s*(From|De|من)\s*:\s*.+", re.I)
_FWD = re.compile(r"^\s*-{2,}\s*(Forwarded message|رسالة محولة|رسالة معاد توجيهها)\s*-{2,}\s*$", re.I)
_FWD_SUBJ = re.compile(r"(?i)^\s*(fw|fwd)\s*:")


def split_message(body: str, subject: str = "") -> dict:
    """Return {'new': str, 'quoted': str, 'forwarded': bool, 'fwd_text': str}.

    New text = everything before the first reply header / quote block. A forward keeps the forwarded block
    SEPARATE: it is not the customer's own wording and must not be read as a new request from this sender.
    """
    lines = normalize(body).replace("\r\n", "\n").split("\n")
    new, rest = [], []
    in_rest = False
    forwarded = False
    fwd_lines: list[str] = []
    for i, ln in enumerate(lines):
        if in_rest:
            rest.append(ln)
            continue
        if _FWD.match(ln):
            forwarded = True
            in_rest = True
            fwd_lines = lines[i + 1:]
            rest.append(ln)
            continue
        if any(p.match(ln) for p in _REPLY_HDR):
            in_rest = True
            rest.append(ln)
            continue
        if _HDR_BLOCK.match(ln) and i + 1 < len(lines) and re.match(r"^\s*(Sent|Date|To|إلى|التاريخ|تم الإرسال)\s*:", lines[i + 1], re.I):
            in_rest = True
            rest.append(ln)
            continue
        if ln.lstrip().startswith(">"):
            in_rest = True
            rest.append(ln)
            continue
        new.append(ln)
    # trailing mobile signature lines are kept; they are harmless for analysis
    if _FWD_SUBJ.match(subject or ""):
        forwarded = True
    return {"new": "\n".join(new).strip(), "quoted": "\n".join(rest).strip(), "forwarded": forwarded,
            "fwd_text": "\n".join(fwd_lines).strip()}
