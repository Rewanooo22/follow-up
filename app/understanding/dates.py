"""Deterministic date / time / deadline-phrase extraction, English and Arabic (MSA and common Egyptian forms).

Rules (from the brief):
 - every candidate keeps the exact sentence that supports it;
 - an ambiguous phrase is never silently turned into a confirmed date: ambiguity is listed, confidence is lowered,
   and vague phrases ("soon", "قريبا") get no date at all;
 - every candidate is PENDING_ADMIN_REVIEW. This module cannot create or approve a deadline.
Unverified limits: no holiday calendar, no timezone conversion, Hijri dates are not parsed.
"""
from __future__ import annotations
import re
from datetime import date, timedelta
from .text import match_form, normalize, sentences
from .schema import DeadlineCandidate, Evidence

EN_M = {"jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4, "may": 5,
        "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
        "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12}
AR_M = {"يناير": 1, "كانون الثاني": 1, "فبراير": 2, "شباط": 2, "مارس": 3, "اذار": 3, "ابريل": 4, "نيسان": 4,
        "مايو": 5, "ايار": 5, "يونيو": 6, "حزيران": 6, "يوليو": 7, "تموز": 7, "اغسطس": 8, "سبتمبر": 9, "ايلول": 9,
        "اكتوبر": 10, "تشرين الاول": 10, "نوفمبر": 11, "تشرين الثاني": 11, "ديسمبر": 12, "كانون الاول": 12}
MONTHS = {**EN_M, **AR_M}
_MON_RX = "|".join(sorted((re.escape(k) for k in MONTHS), key=len, reverse=True))
EN_WD = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
         "mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3, "thurs": 3, "fri": 4, "sat": 5, "sun": 6}
AR_WD = {"الاثنين": 0, "الثلاثاء": 1, "الاربعاء": 2, "الخميس": 3, "الجمعه": 4, "السبت": 5, "الاحد": 6}
NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        "ثلاثه": 3, "اربعه": 4, "خمسه": 5, "ستة": 6, "سته": 6, "سبعه": 7, "ثمانيه": 8, "تسعه": 9, "عشره": 10}
CUE = re.compile(r"(?:\bby\b|\bbefore\b|\buntil\b|\btill\b|no later than|not later than|\bdeadline\b|\bdue\b|expires?|"
                 r"expiry|\blatest\b|must be|need(?:s|ed)? (?:it|this|them)? ?by|قبل|حتي|لغايه|اخر موعد|الموعد النهائي|"
                 r"ينتهي|تنتهي|اقصاه|مهله|لا يتجاوز|موعد التسليم|المهله|\bwithin\b|خلال|في غضون|فى غضون)")
# A date plus an explicit time of day inside a sentence that asks for something is a requested time (M7). A bare date never qualifies.
REQUEST_MARK = re.compile(r"(?:\bplease\b|\bkindly\b|\bcould you\b|\bcan you\b|\bschedule\b|\barrange\b|\bbook\b|\bneed\b|\bwould like\b|ياريت|نرجو|برجاء|محتاج|ممكن|لازم|عايز|نحتاج)")
CUE_AFTER = re.compile(r"^[\s,.;:)\-]{0,4}(?:at the latest|at the latest\b|or earlier|قبله|قبل ذلك|قبل ذلك الموعد|before that|prior to that|is the deadline)")
_VAGUE = re.compile(r"(?<![\w])(asap|as soon as possible|soon|urgent(?:ly)?|immediately|right away|at the earliest|"
                    r"قريبا|في اسرع وقت|باسرع وقت|فورا|حالا|بشكل عاجل|في اقرب وقت|باقرب وقت)(?![\w])")
_D = r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?"
P_ISO = re.compile(r"(?<!\d)(20\d\d)-(\d{1,2})-(\d{1,2})(?!\d)")
P_NUM = re.compile(r"(?<![\d/.\-])(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4}|\d{2})(?![\d/\-]|\.\d)")
P_DMY = re.compile(rf"{_D}\s*(?:of\s+)?({_MON_RX})\b[,\s]*(\d{{4}})?")
P_MDY = re.compile(rf"\b({_MON_RX})\s+{_D}(?!\d)(?:\s*,?\s*(\d{{4}}))?")
P_TIME12 = re.compile(r"(?<![\d:])(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)(?![a-z])")
P_TIME24 = re.compile(r"(?<![\d:.])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])")
P_TIME_AR = re.compile(r"(?:الساعه|الساعة)\s*(\d{1,2})(?::(\d{2}))?\s*(صباحا|مساء|ظهرا|ص|م)?")
P_TODAY = re.compile(r"(?<![\w])(today|tonight|tomorrow|day after tomorrow|yesterday|eod|end of (?:the )?day|اليوم|الليله|[وف]?غدا|[وف]?بكره|بعد غد|امس|اخر اليوم)(?![\w])")
P_WD = re.compile(r"(?<![\w])(?:(next|this|coming|on|by|before|until|every)\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)(?![\w])")
P_WD_AR = re.compile(r"(?<![\w])(?:يوم\s+)?(الاثنين|الثلاثاء|الاربعاء|الخميس|الجمعه|السبت|الاحد)(\s+(?:القادم|الجاي|القادمه|الجايه|الجاى))?")
P_IN_N = re.compile(r"\b(within|in|after)\s+(\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|a)\s*(business |working )?(hours?|days?|weeks?)\b")
P_N_AR = re.compile(r"(?<![\w])(خلال|بعد|في غضون|فى غضون)\s+(\d{1,3}|ثلاثه|اربعه|خمسه|سته|سبعه|ثمانيه|تسعه|عشره)?\s*(يومين|اسبوعين|ساعتين|ايام|يوم|اسابيع|اسبوع|ساعات|ساعه)")
P_PERIOD = re.compile(r"(?<![\w])(end of (?:the |this |next )?(?:week|month|year)|(?:next|this|coming) (?:week|month)|"
                      r"نهايه (?:هذا |ال)?(?:الاسبوع|الشهر)|(?:ال)?(?:اسبوع|شهر) (?:القادم|الجاي|الجايه|القادمه)|"
                      r"الاسبوع (?:القادم|الجاي)|الشهر (?:القادم|الجاي))(?![\w])")


def _valid(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _ev(msg_idx, text, a, b):
    return Evidence(message_index=msg_idx, text=text[a:b][:600])


def _next_weekday(anchor: date, wd: int, strict_after=True) -> date:
    delta = (wd - anchor.weekday()) % 7
    if delta == 0 and strict_after:
        delta = 7
    return anchor + timedelta(days=delta)


def extract(text: str, message_index: int = 0, anchor: date | None = None) -> list[DeadlineCandidate]:
    """Find date phrases in ONE message's new text (not quoted history). `text` must already be normalised."""
    out: list[DeadlineCandidate] = []
    text = normalize(text)
    for sent in sentences(text):
        f = match_form(sent)   # same length as sent
        if len(f) != len(sent):  # safety: never mis-slice evidence
            f = sent.lower()
        cands = []  # (start, end, kind, date|None, time|None, ambiguity[], conf, anchor_used)
        taken: list[tuple[int, int]] = []

        def free(a, b):
            return all(b <= x or a >= y for x, y in taken)

        def add(a, b, kind, d, t, amb, conf, anc=None):
            if free(a, b):
                taken.append((a, b))
                cands.append([a, b, kind, d, t, amb, conf, anc])

        for m in P_ISO.finditer(f):
            d = _valid(int(m[1]), int(m[2]), int(m[3]))
            add(*m.span(), "explicit_date", d, None, [] if d else ["invalid calendar date"], 0.95 if d else 0.2)
        for m in P_NUM.finditer(f):
            a, b, y = int(m[1]), int(m[2]), int(m[3])
            amb = []
            if y < 100:
                y += 2000
                amb.append("two-digit year assumed 20xx")
            if a > 12 and b <= 12:
                d = _valid(y, b, a)
            elif b > 12 and a <= 12:
                d = _valid(y, a, b)
                amb.append("month/day order is US style (second number above 12)")
            elif a <= 12 and b <= 12:
                d = _valid(y, b, a)
                if a != b:
                    amb.append("day/month order not stated: read as dd/mm (project display format), could be mm/dd")
            else:
                d = None
            add(*m.span(), "explicit_date", d, None, amb if d else amb + ["invalid calendar date"],
                (0.9 if not amb else 0.55) if d else 0.2)
        for m in P_DMY.finditer(f):
            mon = MONTHS[m[2]]
            amb = []
            y = int(m[3]) if m[3] else None
            if y is None:
                if anchor:
                    y = anchor.year
                    d = _valid(y, mon, int(m[1]))
                    if d and d < anchor:
                        y += 1
                        d = _valid(y, mon, int(m[1]))
                    amb.append("year not stated: next occurrence after the message date assumed")
                else:
                    d = None
                    amb.append("year not stated and no message date")
            else:
                d = _valid(y, mon, int(m[1]))
            add(*m.span(), "explicit_date", d, None, amb if d else amb + ["invalid calendar date"],
                (0.9 if not amb else 0.6) if d else 0.2)
        for m in P_MDY.finditer(f):
            mon = MONTHS[m[1]]
            if m[1] in AR_M:
                continue
            amb = []
            y = int(m[3]) if m[3] else None
            if y is None:
                if anchor:
                    y = anchor.year
                    d = _valid(y, mon, int(m[2]))
                    if d and d < anchor:
                        y += 1
                        d = _valid(y, mon, int(m[2]))
                    amb.append("year not stated: next occurrence after the message date assumed")
                else:
                    d = None
                    amb.append("year not stated and no message date")
            else:
                d = _valid(y, mon, int(m[2]))
            add(*m.span(), "explicit_date", d, None, amb if d else amb + ["invalid calendar date"],
                (0.9 if not amb else 0.6) if d else 0.2)
        for m in P_IN_N.finditer(f):
            n = 1 if m[2] == "a" else (int(m[2]) if m[2].isdigit() else NUMW[m[2]])
            unit = m[4].rstrip("s")
            amb = ["relative to the message date, not to the date the email was read"]
            if unit == "hour":
                d = anchor
                amb.append("hours-level deadline: exact time depends on send time, not resolved")
            else:
                d = anchor + timedelta(days=n * (7 if unit == "week" else 1)) if anchor else None
            if not anchor:
                amb.append("no message date to resolve from")
            if m[3]:
                amb.append("business-day counting not applied")
            add(*m.span(), "relative", d, None, amb, 0.5 if d else 0.2, anchor.isoformat() if anchor else None)
        for m in P_N_AR.finditer(f):
            unit = m[3]
            n = {"يومين": 2, "اسبوعين": 2, "ساعتين": 2}.get(unit)
            if n is None:
                n = (int(m[2]) if m[2] and m[2].isdigit() else NUMW.get(m[2] or "", 1))
            amb = ["relative to the message date, not to the date the email was read"]
            wk = unit in ("اسبوع", "اسبوعين", "اسابيع")
            hr = unit in ("ساعه", "ساعات", "ساعتين")
            d = anchor if hr else (anchor + timedelta(days=n * (7 if wk else 1)) if anchor else None)
            if hr:
                amb.append("hours-level deadline: exact time depends on send time, not resolved")
            if not anchor:
                amb.append("no message date to resolve from")
            add(*m.span(), "relative", d, None, amb, 0.5 if d else 0.2, anchor.isoformat() if anchor else None)
        for m in P_TODAY.finditer(f):
            w = m[1].lstrip("وف")
            off = {"today": 0, "tonight": 0, "tomorrow": 1, "day after tomorrow": 2, "yesterday": -1, "eod": 0,
                   "end of day": 0, "end of the day": 0, "اليوم": 0, "الليله": 0, "غدا": 1, "بكره": 1, "بعد غد": 2,
                   "امس": -1, "اخر اليوم": 0}.get(w if w in ("اليوم",) or m[1][0] not in "وف" or w not in ("غدا", "بكره") else w, 0)
            if m[1] in ("tomorrow",):
                off = 1
            amb = ["relative to the message date"]
            if w in ("eod", "end of day", "end of the day", "اخر اليوم"):
                amb.append("end of day: time not stated")
            add(*m.span(), "relative", (anchor + timedelta(days=off)) if anchor else None, None,
                amb + ([] if anchor else ["no message date to resolve from"]), 0.7 if anchor else 0.2,
                anchor.isoformat() if anchor else None)
        for m in P_WD.finditer(f):
            wd = EN_WD[m[2]]
            qual = m[1]
            if qual == "every":
                continue
            amb = []
            if qual in (None, "on", "by", "before", "until"):
                amb.append("weekday only: next occurrence after the message date assumed")
            elif qual == "this":
                amb.append("'this <weekday>' read as the next occurrence")
            elif qual == "next":
                amb.append("'next <weekday>' is ambiguous (the coming one, or the one after): coming one assumed")
            d = _next_weekday(anchor, wd) if anchor else None
            if not anchor:
                amb.append("no message date to resolve from")
            a0 = m.start(2) if qual in ("on", "by", "before", "until") else m.start()
            add(a0, m.end(), "relative", d, None, amb + ["relative to the message date"], 0.55 if d else 0.2,
                anchor.isoformat() if anchor else None)
        for m in P_WD_AR.finditer(f):
            wd = AR_WD[m[1]]
            amb = ["weekday only: next occurrence after the message date assumed"]
            d = _next_weekday(anchor, wd) if anchor else None
            if not anchor:
                amb.append("no message date to resolve from")
            add(*m.span(), "relative", d, None, amb + ["relative to the message date"], 0.55 if d else 0.2,
                anchor.isoformat() if anchor else None)
        for m in P_PERIOD.finditer(f):
            add(*m.span(), "relative", None, None, ["period, not a date: no exact day stated; not resolved"], 0.3,
                anchor.isoformat() if anchor else None)
        for m in _VAGUE.finditer(f):
            add(*m.span(), "vague", None, None, ["no date or time stated: not resolved"], 0.3)
        # times
        times = []
        for m in P_TIME12.finditer(f):
            h = int(m[1]) % 12 + (12 if m[3].startswith("p") else 0)
            if int(m[1]) <= 12:
                times.append((m.start(), m.end(), f"{h:02d}:{int(m[2] or 0):02d}", []))
        for m in P_TIME24.finditer(f):
            if free(*m.span()):
                times.append((m.start(), m.end(), f"{int(m[1]):02d}:{m[2]}", []))
        for m in P_TIME_AR.finditer(f):
            h = int(m[1])
            amb = []
            if m[3] in ("مساء", "م") and h < 12:
                h += 12
            elif m[3] in ("ظهرا",) and h < 12 and h != 12:
                h = h + 12 if h < 6 else h
            elif m[3] in ("صباحا", "ص") and h == 12:
                h = 0
            elif not m[3] and h <= 12:
                amb.append("am/pm not stated")
            times.append((m.start(), m.end(), f"{h:02d}:{int(m[2] or 0):02d}", amb))
        dated = [c for c in cands if c[2] in ("explicit_date", "relative") and c[3] is not None]
        orig = {id(c): (c[0], c[1]) for c in dated}
        for ts, te, tv, tamb in sorted(times):
            free_dates = [c for c in dated if c[4] is None]
            near = None
            if free_dates:
                def dist(c):
                    oa, ob = orig[id(c)]
                    return min(abs(ts - ob), abs(oa - te))
                near = min(free_dates, key=dist)
                if dist(near) > 30:
                    near = None
            if near is not None:
                near[4] = tv
                near[5] = near[5] + tamb
                near[0], near[1] = min(near[0], ts), max(near[1], te)
                if near[2] == "explicit_date":
                    near[2] = "explicit_datetime"
            else:
                cands.append([ts, te, "time_only", None, tv, tamb + ["time without a date"], 0.4, None])
        for a, b, kind, d, t, amb, conf, anc in sorted(cands, key=lambda c: c[0]):
            pre = f[max(0, a - 45):a]
            cue = bool(CUE.search(pre)) or bool(CUE.search(f[a:b])) or bool(CUE_AFTER.search(f[b:b + 40]))
            if not cue and d is not None and t is not None and REQUEST_MARK.search(f):
                cue = True
            out.append(DeadlineCandidate(
                phrase=sent[a:b], kind=kind, is_deadline_cue=cue, resolved_date=d.isoformat() if d else None,
                resolved_time=t, anchor_date=anc, ambiguity=amb, confidence=round(conf, 2),
                evidence=Evidence(message_index=message_index, text=sent[:600])))
    return out
