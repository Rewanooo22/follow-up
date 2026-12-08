"""Rule-based entity, reference and amount extraction (deterministic, English + Arabic).

Honest limits: person and organisation detection relies on honorifics, greeting/signature positions and company
suffixes. Arabic names without an honorific are missed. A pre-trained NER model is evaluated separately in the
benchmark (see benchmark/RESULTS.md) and plugs in through providers.NerProvider.
"""
from __future__ import annotations
import re
from .schema import Entity, Evidence
from .text import match_form

EMAIL_RX = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_RX = re.compile(r"(?<!\d)(?:\+?20|0)?1[0125]\d{8}(?!\d)|(?<!\d)\+\d{8,14}(?!\d)")
REF_RX = re.compile(r"(?i)\b(?:invoice|inv|order|po|purchase order|contract|ticket|shipment|quotation|quote|rfq|project|job|case|ref(?:erence)?)\s*(?:no\.?|number|#|:|-)?\s*([A-Z]{0,4}[-/]?\d[\w\-/]{2,18})")
REF_AR_RX = re.compile(r"(?:فاتوره|فاتورة|طلب|امر شراء|أمر شراء|عقد|تذكره|تذكرة|شحنه|شحنة|مشروع|عرض سعر)\s*(?:رقم|#|:)?\s*([A-Za-z]{0,4}[-/]?\d[\w\-/]{2,18})")
AMT_RX = re.compile(r"(?i)(?:(?:EGP|USD|EUR|SAR|AED|LE|E£|\$|€)\s?(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s?(?:EGP|USD|EUR|SAR|AED|LE|جنيه|دولار|ريال|درهم|يورو))")
HONOR_EN = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Eng|Engr|Prof)\.?\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})")
HONOR_AR = re.compile(r"(?:الاستاذ|الأستاذ|استاذ|أستاذ|الدكتور|دكتور|د\.|المهندس|مهندس|م\.|السيد|الست|السيده|السيدة|حضرة)\s+([\u0621-\u064A]{2,}(?:\s+[\u0621-\u064A]{2,}){0,2})")
GREET = re.compile(r"(?m)^\s*(?:Dear|Hi|Hello|Hey)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s*[,:]?\s*$")
SIGN = re.compile(r"(?mi)^\s*(?:best regards|kind regards|regards|thanks|thank you|sincerely|مع تحياتي|تحياتي|مع خالص التحية|شكرا)[,\s]*\n\s*([A-Z\u0621-\u064A][^\n,@\d]{2,40})\s*$")
ORG_EN = re.compile(r"\b([A-Z][\w&]+(?:\s+[A-Z][\w&]+){0,3}\s+(?:Ltd\.?|LLC|Inc\.?|Co\.?|Company|Corp\.?|Group|Industries|Engineering|Technologies|Contracting|Trading))\b")
ORG_AR = re.compile(r"(?:شركة|مؤسسة|مجموعة|مصنع)\s+([\u0621-\u064A]{2,}(?:\s+[\u0621-\u064A]{2,}){0,2})")
DEPT = {"accounting": "Accounting", "accounts": "Accounting", "finance": "Finance", "support": "Support",
        "technical support": "Technical support", "sales": "Sales", "procurement": "Procurement", "purchasing": "Procurement",
        "logistics": "Logistics", "shipping": "Logistics", "quality": "Quality", "maintenance": "Maintenance",
        "engineering department": "Engineering", "hr": "HR",
        "الحسابات": "Accounting", "المحاسبه": "Accounting", "الماليه": "Finance", "الدعم الفني": "Technical support",
        "الدعم": "Support", "المبيعات": "Sales", "المشتريات": "Procurement", "الشحن": "Logistics",
        "الجوده": "Quality", "الصيانه": "Maintenance", "قسم الهندسه": "Engineering"}
DEPT_WORDS = re.compile(r"(?i)^(?:best|kind|thanks|thank|regards|sincerely|team|sales|support|finance|accounts|شكرا|تحياتي|مع)")
_STOP_NAMES = {"Team", "Support", "Sir", "Madam", "All", "There", "Everyone"}


def _ev(idx, text, a, b):
    # evidence is the surrounding line, always an exact substring
    ls = text.rfind("\n", 0, a) + 1
    le = text.find("\n", b)
    le = len(text) if le < 0 else le
    return Evidence(message_index=idx, text=text[ls:le][:600])


def extract_entities(text: str, idx: int) -> list[Entity]:
    out, seen = [], set()

    def add(kind, value, a, b):
        key = (kind, value.lower().strip())
        if key in seen or not value.strip():
            return
        seen.add(key)
        out.append(Entity(kind=kind, value=value.strip(), evidence=_ev(idx, text, a, b)))

    for m in EMAIL_RX.finditer(text):
        add("email", m.group(), m.start(), m.end())
    for m in PHONE_RX.finditer(text):
        add("phone", m.group(), m.start(), m.end())
    for rx in (REF_RX, REF_AR_RX):
        for m in rx.finditer(text):
            add("reference", m.group(1), m.start(), m.end())
    for m in AMT_RX.finditer(text):
        add("amount", m.group(), m.start(), m.end())
    for rx in (HONOR_EN, HONOR_AR, GREET, SIGN):
        for m in rx.finditer(text):
            v = m.group(1).strip()
            if v.split()[0] in _STOP_NAMES or len(v) < 3:
                continue
            add("person", v, m.start(1), m.end(1))
    # bare-name signature: last short line of the message, 1-3 words, letters only, after at least one other line
    lines = [l.strip() for l in text.strip().split("\n") if l.strip()]
    if len(lines) >= 2:
        last = lines[-1]
        if re.fullmatch(r"(?:[A-Z][a-z]{2,}(?:\s[A-Z][a-z]{2,}){0,2}|[\u0621-\u064A]{2,}(?:\s[\u0621-\u064A]{2,}){0,2})", last) \
                and last.split()[0] not in _STOP_NAMES and not DEPT_WORDS.search(match_form(last)):
            add("person", last, text.rfind(last), text.rfind(last) + len(last))
    for rx in (ORG_EN, ORG_AR):
        for m in rx.finditer(text):
            add("organization", m.group(1) if rx is ORG_AR else m.group(1), m.start(1), m.end(1))
    f = match_form(text)
    if len(f) == len(text):
        for k, v in DEPT.items():
            for m in re.finditer(r"(?<![\w])" + re.escape(match_form(k)) + r"(?![\w])", f):
                add("department", v, m.start(), m.end())
                break
    return out


def reference_tokens(text: str) -> set[str]:
    s = set()
    for rx in (REF_RX, REF_AR_RX):
        for m in rx.finditer(text):
            s.add(re.sub(r"[^A-Za-z0-9]", "", m.group(1)).upper())
    return s
