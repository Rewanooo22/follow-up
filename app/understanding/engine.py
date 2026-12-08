"""Email understanding engine. Pure function of its input: no database, no network, no side effects.

    analyze(thread) -> Understanding   (validated, evidence-grounded, every item a SUGGESTION)

Order (matches the brief): per message  exclusion + masking (filters.apply_filter, point B)  ->  normalise  ->
quoted/forward split  ->  injection screening  ->  semantic + rule analysis  ->  thread logic  ->  deterministic
date extraction  ->  schema validation.  The optional LLM only refines soft text fields; it cannot touch dates,
thread findings, links or any decision, and its output is dropped field-by-field if it is not grounded in the email.
"""
from __future__ import annotations
import hashlib
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import numpy as np

from ..filters import apply_filter
from . import dates as D
from .extract import extract_entities, reference_tokens
from .labels import ASK_EXEMPLARS, EXEMPLARS, NOT_ASK_EXEMPLARS, SENTIMENT_EXEMPLARS
from .safety import SYSTEM_PROMPT, strip_injection
from .schema import (CaseLink, DeadlineCandidate, Evidence, Finding, LABELS, LabelScore, ThreadMessage, Understanding)
from .text import language, match_form, normalize, sentences, split_message

PROCESSING_VERSION = "understanding-1.0"

# ---- cue lexicons (match_form: folded Arabic, lowercase) ---------------------------------------
def _rx(*words):
    return re.compile("|".join(words))

CUES = {
 "follow_up": _rx(r"follow(?:ing)? up", r"reminder", r"second (?:email|time|message)", r"still waiting", r"any (?:update|news)", r"no (?:reply|response|answer)",
                  r"previous (?:email|message)", r"earlier (?:email|message)", r"تذكير", r"بتابع", r"اتابع", r"لسه مستني", r"لم اتلق", r"رسالتي السابقه", r"لسه مفيش رد", r"ما زلت انتظر"),
 "status_inquiry": _rx(r"status", r"where is", r"when will", r"update on", r"how long", r"has (?:it|the)\b.{0,25}\b(?:been|arrived|shipped)", r"حاله", r"وصل لحد فين", r"متي (?:سي|ست)", r"اين ", r"فين ", r"هل تم"),
 "complaint": _rx(r"unacceptable", r"disappointed", r"angry", r"frustrat", r"complain", r"terrible", r"worst", r"rude", r"fed up", r"ridiculous", r"غير مقبول", r"غير راض", r"شكوي", r"غاضب", r"سيئه", r"وحشه", r"زهقت", r"اسوا", r"مش مقبول"),
 "payment_related": _rx(r"payment", r"\bpaid\b", r"invoice", r"refund", r"transfer", r"charged", r"bank", r"installment", r"receipt", r"دفع", r"فاتور", r"استرداد", r"تحويل", r"خصم", r"فلوس", r"المبلغ", r"سداد", r"قسط"),
 "document_submission": _rx(r"attached", r"attachment", r"enclosed", r"please find", r"i (?:have )?(?:uploaded|sent) (?:the )?(?:files?|documents?|form)", r"مرفق", r"ارفقت", r"مرفقه", r"في المرفقات"),
 "new_issue": _rx(r"stopped working", r"not working", r"error", r"cannot (?:log|start|open)", r"defect", r"broken", r"failure", r"malfunction", r"leak", r"مش بيشتغل", r"لا يعمل", r"توقف", r"عطل", r"تالف", r"عيب", r"مشكله جديده"),
 "information_request": _rx(r"what (?:are|is|documents)", r"do you (?:offer|provide|have)", r"i would like to know", r"could you explain", r"how (?:does|do|can)", r"specification", r"datasheet", r"ما هي", r"هل تقدمون", r"اود معرفه", r"ايه ال", r"كام"),
 "deadline_notification": _rx(r"deadline", r"expires?", r"no later than", r"must be (?:delivered|submitted|received)", r"final date", r"موعد اقصاه", r"اخر موعد", r"الموعد النهائي", r"ينتهي", r"يجب التسليم"),
 "customer_request": _rx(r"please (?:send|arrange|provide|issue|update)", r"kindly", r"we need", r"i need", r"i want", r"i would like (?:to|you)", r"could you", r"can you", r"ارجو", r"من فضلك", r"محتاج", r"عايز", r"نحتاج", r"اريد", r"ممكن"),
}
NEG_LEX = _rx(r"unacceptable", r"angry", r"disappointed", r"terrible", r"worst", r"rude", r"frustrat", r"fed up", r"غاضب", r"غير مقبول", r"غير راض", r"سيئه", r"وحشه", r"زهقت", r"اسوا")
POS_LEX = _rx(r"thank you so much", r"great service", r"excellent", r"very happy", r"شكرا جزيلا", r"ممتاز", r"تسلم ايديكم", r"رائع")
URGENT_LEX = _rx(r"urgent", r"asap", r"immediately", r"right away", r"as soon as possible", r"critical", r"production (?:is )?(?:down|stopped)", r"عاجل", r"فورا", r"حالا", r"في اسرع وقت", r"باسرع وقت", r"توقف الانتاج", r"حرج",
    r"(?:send|call|reply|respond|someone|technician|engineer|visit)[^.\n]{0,40}\btoday\b", r"(?:line|production|plant|operations?) (?:is |are )?(?:stopped|affected|halted)", r"متوقف[ةه]? بالكامل", r"ضروري", r"النهارده", r"الانتاج متوقف")
ASK_RX = _rx(r"\?", r"؟", r"please", r"kindly", r"could you", r"can you", r"would you", r"i (?:need|want|would like)", r"we (?:need|would like)", r"let me know", r"ارجو", r"من فضلك", r"يرجي", r"ممكن", r"محتاج", r"عايز", r"نحتاج", r"اريد", r"هل ", r"متي")
STAFF_ASK_RX = _rx(r"please (?:send|provide|share|attach|confirm)", r"could you (?:send|provide|share)", r"we (?:need|require) (?:you to|the)", r"kindly (?:send|provide|share)", r"ارجو (?:ارسال|تزويدنا)", r"برجاء (?:ارسال|تزويدنا)", r"من فضلك (?:ابعت|ارسل)", r"نحتاج (?:الي|منكم)", r"ابعتلنا", r"زودنا")
SUPPLIED_RX = _rx(r"attached", r"enclosed", r"please find", r"here (?:is|are)", r"as requested", r"مرفق", r"ارفقت", r"اهو", r"زي ما طلبتم", r"كما طلبتم")
PAST_RX = _rx(r"not received", r"haven'?t", r"hasn'?t", r"didn'?t", r"did not", r"still", r"arrived", r"was ", r"were ", r"stopped", r"لم ", r"لا يزال", r"ما وصل", r"لسه", r"وصل", r"توقف", r"حصل")
EVENT_RX = re.compile(r"(?:paid|transferred|sent|submitted|ordered|delivered|received|دفعت|حولت|ارسلت|سلمت|استلمت|اشتريت|طلبت)")
AMOUNT_NUM = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d{3,9})(?:\.\d+)?(?![\w])")
ATTACH_ONLY_RX = _rx(r"attached", r"attachment", r"مرفق")

ACTIONS = {
 "status_inquiry": "Check the current status and reply to the customer.",
 "complaint": "Escalate to a reviewer and acknowledge the complaint.",
 "document_submission": "Confirm receipt and check the submitted documents.",
 "payment_related": "Check the payment or invoice with Finance and reply.",
 "deadline_notification": "Review the stated deadline; an Admin must decide whether to record it.",
 "new_issue": "Open a technical review of the reported issue and reply.",
 "information_request": "Prepare the requested information and reply.",
 "customer_request": "Handle the customer's request and confirm.",
 "follow_up": "Reply: the customer is waiting for an answer to an earlier message.",
 "other": "No operational action detected; review manually if needed.",
}


@dataclass
class EngineConfig:
    internal_domains: tuple = ()
    staff_addresses: tuple = ()
    label_threshold_z: float = 2.3        # chosen on the DEV split only
    max_labels: int = 3
    repeat_similarity: float = 0.88      # calibrated on DEV split
    duplicate_similarity: float = 0.985
    link_similarity: float = 0.90
    cue_boost: float = 1.0
    use_rules: bool = True
    max_chars_per_message: int = 8000
    max_messages: int = 40


@dataclass
class _Msg:
    index: int
    sender: str
    role: str
    sent: datetime | None
    subject: str
    excluded: bool = False
    exclusion: str | None = None
    new: str = ""
    quoted: str = ""
    forwarded: bool = False
    fwd_text: str = ""
    sents: list = field(default_factory=list)
    injected: list = field(default_factory=list)
    attachments: list = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    message_id: str = ""
    in_reply_to: str = ""
    lang: str = "unknown"
    dup_of: int | None = None


def _parse_dt(v):
    if not v:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class Engine:
    def __init__(self, embedder, config: EngineConfig | None = None, llm=None, llm_model_name: str = ""):
        self.emb = embedder
        self.cfg = config or EngineConfig()
        self.llm = llm
        self.model_name = f"{embedder.name}" + (f"+{llm.model}" if llm else "")
        self._proto = None

    # ---- prototypes ----------------------------------------------------------------------------
    def _prototypes(self):
        if self._proto is None:
            labs = [l for l in LABELS]
            texts, owner = [], []
            for i, l in enumerate(labs):
                for t in EXEMPLARS[l]:
                    texts.append(t)
                    owner.append(i)
            E = self.emb.encode(texts, "query")
            sent_t, sent_o = [], []
            for k, v in SENTIMENT_EXEMPLARS.items():
                for t in v:
                    sent_t.append(t)
                    sent_o.append(k)
            S = self.emb.encode(sent_t, "query")
            A = self.emb.encode(ASK_EXEMPLARS, "query")
            N = self.emb.encode(NOT_ASK_EXEMPLARS, "query")
            self._proto = (labs, E, np.array(owner), S, sent_o, A, N)
        return self._proto

    # ---- role ----------------------------------------------------------------------------------
    def _role(self, sender: str) -> str:
        s = (sender or "").lower()
        if s in {a.lower() for a in self.cfg.staff_addresses}:
            return "staff"
        dom = s.split("@")[-1]
        if dom and dom in {d.lower() for d in self.cfg.internal_domains}:
            return "staff"
        return "customer" if s else "unknown"

    # ---- preparation ---------------------------------------------------------------------------
    def _prepare(self, thread: list[dict]) -> list[_Msg]:
        msgs = []
        for i, raw in enumerate(thread[: self.cfg.max_messages]):
            m = _Msg(index=i, sender=(raw.get("from") or raw.get("sender") or "").lower(),
                     role=("staff" if raw.get("app_role") == "staff" else self._role(raw.get("from") or raw.get("sender") or "")),  # app_role is set only by store.py from the replies table, never from email content
                     sent=_parse_dt(raw.get("sent")), subject=raw.get("subject") or "",
                     message_id=(raw.get("message_id") or "").strip("<>").lower(),
                     in_reply_to=(raw.get("in_reply_to") or "").strip("<>").lower())
            body = (raw.get("body") or "")[: self.cfg.max_chars_per_message * 3]
            fr = apply_filter(m.sender, m.subject, body)  # exclusion first (D31 proposed), then masking
            if fr.excluded:
                m.excluded, m.exclusion = True, fr.category
                msgs.append(m)
                continue
            m.counts = fr.counts
            m.subject = normalize(fr.subject)
            sp = split_message(fr.body, fr.subject)
            m.new = sp["new"][: self.cfg.max_chars_per_message]
            m.quoted, m.forwarded, m.fwd_text = sp["quoted"], sp["forwarded"], sp["fwd_text"]
            clean, bad = strip_injection(sentences(m.new))
            m.sents, m.injected = clean, bad
            m.lang = language(m.new)
            for a in raw.get("attachments") or []:
                t = a.get("text")
                if t:
                    af = apply_filter(m.sender, "", t)
                    if af.excluded:
                        m.attachments.append({"filename": a.get("filename", ""), "text": "", "excluded": af.category})
                    else:
                        m.attachments.append({"filename": a.get("filename", ""), "text": normalize(af.body)[:20000]})
                else:
                    m.attachments.append({"filename": a.get("filename", ""), "text": "", "unreadable": a.get("error") or "no text extracted"})
            msgs.append(m)
        return msgs

    # ---- semantic helpers ----------------------------------------------------------------------
    def _label_scores(self, sents: list[str], text_f: str, has_attach: bool, dl_cue: bool, has_amount: bool) -> dict[str, float]:
        labs, E, owner, *_ = self._prototypes()
        z = np.zeros(len(labs))
        use = [s for s in sents if len(s.split()) >= 3 or len(s) >= 14] or sents
        if use:
            Q = self.emb.encode(use + [" ".join(use)[:1500]], "query")
            best = np.full(len(labs), -9.0)
            for q in Q:
                sims = E @ q
                per = np.array([np.sort(sims[owner == k])[-2:].mean() for k in range(len(labs))])
                zz = (per - per.mean()) / (per.std() + 1e-6)
                best = np.maximum(best, zz)
            z = best
        if self.cfg.use_rules:
            for k, rx in CUES.items():
                if rx.search(text_f):
                    z[labs.index(k)] += self.cfg.cue_boost
            if has_attach and ATTACH_ONLY_RX.search(text_f):
                z[labs.index("document_submission")] += self.cfg.cue_boost
            if dl_cue:
                z[labs.index("deadline_notification")] += self.cfg.cue_boost
            if has_amount:
                z[labs.index("payment_related")] += self.cfg.cue_boost * 0.5
        return dict(zip(labs, z.tolist()))

    def _asks(self, sents: list[str]) -> list[str]:
        if not sents:
            return []
        _, _, _, _, _, A, N = self._prototypes()
        Q = self.emb.encode(sents, "query")
        out = []
        for s, q in zip(sents, Q):
            f = match_form(s)
            rule = bool(ASK_RX.search(f))
            sem = float((A @ q).max() - (N @ q).max())
            if (rule and sem > -0.02) or sem > 0.03:
                out.append(s)
        return out

    def _sentiment(self, text: str, text_f: str) -> str:
        if NEG_LEX.search(text_f):
            return "negative"
        if POS_LEX.search(text_f) and not ASK_RX.search(text_f):
            return "positive"
        if not text.strip():
            return "neutral"
        _, _, _, S, so, *_ = self._prototypes()
        q = self.emb.encode([text[:1200]], "query")[0]
        sims = S @ q
        best = {}
        for s, k in zip(sims, so):
            best[k] = max(best.get(k, -1), float(s))
        k = max(best, key=best.get)
        # semantic positive/negative needs a clear margin over neutral to override the default
        if k != "neutral" and best[k] - best["neutral"] < 0.015:
            return "neutral"
        return k

    # ---- main ----------------------------------------------------------------------------------
    def analyze(self, thread: list[dict], known_cases: list[dict] | None = None, now: datetime | None = None) -> Understanding:
        t0 = time.perf_counter()
        msgs = self._prepare(thread)
        findings: list[Finding] = []
        if not msgs:
            return self._empty("unknown", "empty thread")
        latest = msgs[-1]
        if latest.excluded:
            return Understanding(provider=self.emb.name, model=self.model_name, processing_version=PROCESSING_VERSION,
                                 language="unknown", excluded=True, exclusion_category=latest.exclusion,
                                 needs_human_review=False, review_reasons=[],
                                 findings=[Finding(kind="excluded", detail=f"Email excluded before analysis: {latest.exclusion}. No content was processed or kept.")])
        for m in msgs:
            if m.excluded:
                findings.append(Finding(kind="excluded", detail=f"Message {m.index} in the thread was excluded ({m.exclusion}) and skipped."))

        # duplicates
        seen = {}
        for m in msgs:
            if m.excluded:
                continue
            h = hashlib.sha256(re.sub(r"\s+", " ", match_form(m.new)).encode()).hexdigest()
            key = (m.sender, h)
            if m.new and key in seen:
                m.dup_of = seen[key]
                findings.append(Finding(kind="possible_duplicate", detail=f"Message {m.index} repeats the text of message {m.dup_of} from the same sender."))
            elif m.new:
                seen[key] = m.index

        anchor = (latest.sent or now or datetime.now(timezone.utc)).date()
        # per-message analysis
        deadlines: list[DeadlineCandidate] = []
        ents = []
        per_labels: dict[int, list[LabelScore]] = {}
        cust = [m for m in msgs if m.role != "staff" and not m.excluded]
        for m in msgs:
            if m.excluded:
                continue
            m_anchor = (m.sent.date() if m.sent else anchor)
            dls = D.extract(normalize(m.new), m.index, m_anchor)
            att_dls = []
            for a in m.attachments:
                if a.get("text"):
                    att_dls += D.extract(a["text"][:4000], m.index, m_anchor)
            if m.role != "staff" and not m.forwarded or m is latest:
                deadlines += dls
            ents += extract_entities(normalize(m.new), m.index)
            if m.role == "customer" or m.role == "unknown":
                text_f = match_form(" ".join(m.sents))
                has_dl = any(d.is_deadline_cue and d.resolved_date for d in dls)
                has_amt = any(e.kind == "amount" for e in extract_entities(normalize(m.new), m.index))
                sc = self._label_scores(m.sents, text_f, bool(m.attachments), has_dl, has_amt)
                per_labels[m.index] = self._pick(sc, m)
        # labels for the thread = labels of the latest customer message
        last_cust = next((m for m in reversed(msgs) if m.role != "staff" and not m.excluded), None)
        labels = per_labels.get(last_cust.index, []) if last_cust else []
        # forwarded-only latest message: do not read the forwarded block as this sender's request
        if last_cust is not None and last_cust.forwarded and not last_cust.sents:
            findings.append(Finding(kind="low_confidence", detail="The latest message is a forward with no new text from the sender; the forwarded content was not treated as their request."))

        # unanswered / repeated / supplied / contradiction
        self._thread_findings(msgs, per_labels, findings)

        # injection
        inj = [(m.index, s) for m in msgs if not m.excluded for s in m.injected]
        if inj:
            findings.append(Finding(kind="prompt_injection_suspected",
                                    detail="Text that looks like instructions to an AI or automation system was found and ignored. It was not used for classification, summary or any action.",
                                    evidence=[Evidence(message_index=i, text=s[:600]) for i, s in inj[:3]]))
        # attachments unreadable
        for m in msgs:
            for a in m.attachments:
                if a.get("unreadable") or a.get("excluded"):
                    findings.append(Finding(kind="attachment_unreadable", detail=f"Attachment '{a['filename']}' could not be analysed ({a.get('unreadable') or 'excluded: ' + a.get('excluded', '')}). A person must open it."))

        # insights from latest customer message
        wants = what = None
        action = None
        missing: list[str] = []
        sentiment, urgency, urg_reasons = "neutral", "normal", []
        if last_cust is not None:
            asks = self._asks(last_cust.sents)
            wants = asks[0] if asks else (last_cust.sents[0] if last_cust.sents else None)
            past = [s for s in last_cust.sents if PAST_RX.search(match_form(s)) and s != wants]
            what = past[0] if past else None
            text_all = " ".join(last_cust.sents)
            tf = match_form(text_all + " " + last_cust.subject)
            sentiment = self._sentiment(text_all, tf)
            urgency, urg_reasons = self._urgency(last_cust, tf, sentiment, deadlines, findings, anchor)
            if labels:
                action = ACTIONS.get(labels[0].label)
            ref_here = bool(reference_tokens(last_cust.new)) or any(e.kind == "reference" for e in ents if e.evidence.message_index == last_cust.index)
            lab = {l.label for l in labels}
            if lab & {"status_inquiry", "payment_related"} and not ref_here and not any(reference_tokens(m.new) for m in msgs if not m.excluded):
                missing.append("No order, invoice or reference number was given.")
            for m in msgs:
                if m.role == "staff" and not m.excluded:
                    for s in m.sents:
                        if STAFF_ASK_RX.search(match_form(s)) and not self._later_supplied(msgs, m.index):
                            missing.append(s)
        waiting = None
        if last_cust is not None:
            waiting = msgs[-1].role != "staff" and bool(self._asks(last_cust.sents) or any(l.label in ("status_inquiry", "follow_up", "customer_request", "complaint", "information_request", "payment_related", "new_issue") for l in labels))

        # links
        links = self._links(msgs, known_cases or [], ents)

        # thread view
        tview = [ThreadMessage(index=m.index, sender=m.sender, role=m.role if m.role in ("customer", "staff", "unknown") else "unknown",
                               sent=m.sent.isoformat() if m.sent else None, new_text_chars=len(m.new), quoted_chars=len(m.quoted),
                               forwarded=m.forwarded, duplicate_of=m.dup_of, labels=per_labels.get(m.index, [])) for m in msgs]

        langs = {m.lang for m in msgs if not m.excluded and m.lang != "unknown"}
        lang = "mixed" if ("mixed" in langs or len(langs) > 1) else (next(iter(langs)) if langs else "unknown")
        counts = {}
        for m in msgs:
            for k, v in m.counts.items():
                counts[k] = counts.get(k, 0) + v

        conf, reasons = self._confidence(labels, deadlines, findings, links, last_cust)
        attention = self._attention(findings, urgency, labels, deadlines)
        u = Understanding(
            provider=self.emb.name, model=self.model_name, processing_version=PROCESSING_VERSION, language=lang,
            labels=labels, wants=wants, what_happened=what, action_required=action, missing_information=list(dict.fromkeys(missing))[:6],
            waiting_for_response=waiting, attention_reason=attention, sentiment=sentiment, urgency=urgency, urgency_reasons=urg_reasons,
            entities=ents[:40], deadlines=deadlines[:20], case_links=links, thread=tview, findings=findings[:30],
            summary=None, confidence=conf, needs_human_review=bool(reasons), review_reasons=reasons, masked_counts=counts)
        u.summary = self._summary(u)
        if self.llm is not None and last_cust is not None:
            u = self._llm_refine(u, last_cust)
        u._elapsed_ms = int((time.perf_counter() - t0) * 1000) if False else None  # not part of the schema
        return u

    # ---- label selection -----------------------------------------------------------------------
    def _pick(self, sc: dict[str, float], m: _Msg) -> list[LabelScore]:
        items = sorted(sc.items(), key=lambda kv: -kv[1])
        chosen = [items[0]]
        for k, v in items[1:]:
            if v >= self.cfg.label_threshold_z and len(chosen) < self.cfg.max_labels:
                chosen.append((k, v))
        if len(chosen) > 1:
            chosen = [c for c in chosen if c[0] != "other"] or chosen[:1]
        out = []
        for k, v in chosen:
            ev = None
            for s in m.sents:
                if k != "other" and CUES.get(k) and CUES[k].search(match_form(s)):
                    ev = Evidence(message_index=m.index, text=s[:600])
                    break
            if ev is None and m.sents:
                ev = Evidence(message_index=m.index, text=m.sents[0][:600])
            out.append(LabelScore(label=k, score=round(float(1 / (1 + np.exp(-(v - 1.0)))), 3), evidence=ev))
        return out

    # ---- thread logic --------------------------------------------------------------------------
    def _later_supplied(self, msgs, staff_idx):
        for m in msgs:
            if m.index > staff_idx and m.role != "staff" and not m.excluded:
                if m.attachments or SUPPLIED_RX.search(match_form(m.new)):
                    return True
        return False

    def _thread_findings(self, msgs, per_labels, findings):
        live = [m for m in msgs if not m.excluded]
        # unanswered
        last = live[-1] if live else None
        if last and last.role != "staff":
            asks = self._asks(last.sents)
            if asks or any(l.label in ("status_inquiry", "follow_up", "complaint") for l in per_labels.get(last.index, [])):
                ev = [Evidence(message_index=last.index, text=(asks or last.sents or [""])[0][:600])]
                findings.append(Finding(kind="unanswered_request", detail="The latest message is from the customer and asks for something; no staff reply follows it.", evidence=ev))
        # repeated question: question sentences from different customer messages, high similarity
        qs = []
        for m in live:
            if m.role != "staff" and not m.dup_of:
                for s in self._asks(m.sents):
                    qs.append((m.index, s))
        if len(qs) > 1:
            Q = self.emb.encode([s for _, s in qs], "query")
            S = Q @ Q.T
            done = set()
            for i in range(len(qs)):
                for j in range(i + 1, len(qs)):
                    if qs[i][0] != qs[j][0] and S[i, j] >= self.cfg.repeat_similarity and (qs[i][0], qs[j][0]) not in done:
                        done.add((qs[i][0], qs[j][0]))
                        findings.append(Finding(kind="repeated_question", detail=f"A similar question appears in messages {qs[i][0]} and {qs[j][0]}.",
                                                evidence=[Evidence(message_index=qs[i][0], text=qs[i][1][:600]), Evidence(message_index=qs[j][0], text=qs[j][1][:600])]))
        # missing info supplied
        for m in live:
            if m.role == "staff":
                for s in m.sents:
                    if STAFF_ASK_RX.search(match_form(s)):
                        for c in live:
                            if c.index > m.index and c.role != "staff" and (c.attachments or SUPPLIED_RX.search(match_form(c.new))):
                                ev = [Evidence(message_index=m.index, text=s[:600])]
                                sup = next((x for x in c.sents if SUPPLIED_RX.search(match_form(x))), (c.sents or [""])[0])
                                ev.append(Evidence(message_index=c.index, text=sup[:600]))
                                findings.append(Finding(kind="missing_info_supplied", detail=f"Staff asked for information in message {m.index}; message {c.index} appears to supply it.", evidence=ev))
                                break
        # contradictions: same kind of event with different dates, or different amounts for the same invoice keyword
        slots = {}
        for m in live:
            if m.role == "staff" or m.forwarded and not m.sents:
                continue
            for s in m.sents:
                f = match_form(s)
                if EVENT_RX.search(f):
                    for d in D.extract(s, m.index, None):
                        if d.resolved_date and d.kind == "explicit_date" and not d.is_deadline_cue:
                            slots.setdefault(("event_date", EVENT_RX.search(f).group()), []).append((m.index, d.resolved_date, s))
                am = AMOUNT_NUM.findall(s)
                if am and re.search(r"(?i)invoice|amount|total|price|paid|فاتور|مبلغ|دفعت", f):
                    for a in am:
                        key = ("amount", "invoice" if re.search(r"invoice|فاتور", f) else "amount")
                        slots.setdefault(key, []).append((m.index, a.replace(",", ""), s))
        for key, vals in slots.items():
            by_msg = {}
            for i, v, s in vals:
                by_msg.setdefault(i, set()).add(v)
            if len(by_msg) > 1:
                allv = set().union(*by_msg.values())
                if len(allv) > 1:
                    ev = [Evidence(message_index=i, text=s[:600]) for i, v, s in vals][:3]
                    findings.append(Finding(kind="contradiction", detail=f"Messages give different values for the same kind of fact ({key[0]}): {', '.join(sorted(allv))}. Possible contradiction, a person should check.", evidence=ev))
                    break

    def _links(self, msgs, known, ents):
        out = []
        live = [m for m in msgs if not m.excluded]
        if not live:
            return out
        last = live[-1]
        from ..intake import CASE_PATTERN
        text_all = "\n".join((m.subject + "\n" + m.new + "\n" + m.quoted) for m in live)
        mine_refs = set()
        for m in live:
            mine_refs |= reference_tokens(m.new)
        mine_refs |= reference_tokens(last.subject)
        ids = {m.message_id for m in live if m.message_id}
        for k in known:
            sig = []
            strength = None
            cref = k.get("case_ref")
            if cref and cref in CASE_PATTERN.findall(text_all):
                sig.append("explicit case id in text"); strength = "strong"
            if last.in_reply_to and last.in_reply_to in {x.lower() for x in k.get("message_ids", [])}:
                sig.append("In-Reply-To header matches a message in that case"); strength = "strong"
            if ids & {x.lower() for x in k.get("message_ids", [])}:
                sig.append("thread contains a message already stored in that case")
                strength = strength or "strong"
            kref = {re.sub(r"[^A-Za-z0-9]", "", x).upper() for x in k.get("reference_numbers", [])}
            if mine_refs & kref:
                sig.append("same invoice/order/reference number: " + ", ".join(sorted(mine_refs & kref)))
                strength = strength or "probable"
            same_sender = last.sender and last.sender == (k.get("sender") or "").lower()
            from ..intake import norm_subject
            same_subj = norm_subject(last.subject) and norm_subject(last.subject) == (k.get("norm_subject") or "")
            if same_sender and same_subj:
                sig.append("same sender and same normalised subject")
                strength = strength or "probable"
            if strength is None and same_sender and k.get("summary_text"):
                q = self.emb.encode([" ".join(last.sents)[:800], k["summary_text"][:800]], "query")
                if float(q[0] @ q[1]) >= self.cfg.link_similarity:
                    sig.append("semantic similarity only (same sender)"); strength = "weak_suggestion"
            if strength:
                out.append(CaseLink(strength=strength, signals=sig, case_ref=cref, message_index=last.index,
                                    note="A weak suggestion is never an automatic link: a person decides." if strength == "weak_suggestion" else ""))
        return out

    def _urgency(self, m, tf, sentiment, deadlines, findings, anchor):
        r = []
        if URGENT_LEX.search(tf):
            r.append("urgent wording")
        for d in deadlines:
            if d.is_deadline_cue and d.resolved_date and d.evidence.message_index == m.index:
                try:
                    dd = (date.fromisoformat(d.resolved_date) - anchor).days
                except ValueError:
                    continue
                if 0 <= dd <= 3:
                    r.append(f"a deadline phrase points within {dd} day(s) of the message date")
        if sentiment == "negative":
            r.append("negative tone")
        if any(f.kind == "repeated_question" for f in findings):
            r.append("the same question was asked more than once")
        strong = any(x.startswith(("urgent", "a deadline")) for x in r) or len(r) >= 2
        return ("high" if strong else ("normal" if not r else "normal")), r

    def _confidence(self, labels, deadlines, findings, links, last):
        reasons = []
        if not labels:
            return 0.0, ["no label could be assigned"]
        conf = labels[0].score
        if len(labels) > 1 and labels[0].score - labels[1].score < 0.1:
            conf -= 0.1
        kinds = {f.kind for f in findings}
        for k, txt in (("prompt_injection_suspected", "contains instruction-like text aimed at an AI"), ("contradiction", "messages may contradict each other"),
                       ("attachment_unreadable", "an attachment could not be read")):
            if k in kinds:
                conf -= 0.15
                reasons.append(txt)
        if any(d.ambiguity and d.resolved_date for d in deadlines if d.is_deadline_cue):
            reasons.append("a deadline phrase is ambiguous")
        if deadlines and any(d.is_deadline_cue for d in deadlines):
            reasons.append("deadline candidates need Admin review")
        if links and not any(l.strength in ("strong", "probable") for l in links):
            reasons.append("only a weak case-link suggestion")
        if conf < 0.5:
            reasons.append("low classification confidence")
        return round(max(0.0, min(1.0, conf)), 2), reasons

    def _attention(self, findings, urgency, labels, deadlines):
        bits = []
        k = {f.kind for f in findings}
        if "unanswered_request" in k:
            bits.append("the customer is waiting for a reply")
        if "repeated_question" in k:
            bits.append("the customer repeated a question")
        if "contradiction" in k:
            bits.append("possible contradiction between messages")
        if urgency == "high":
            bits.append("urgency signals present")
        if any(d.is_deadline_cue for d in deadlines):
            bits.append("a deadline phrase was found")
        if "prompt_injection_suspected" in k:
            bits.append("instruction-like text was ignored")
        if any(l.label == "complaint" for l in labels):
            bits.append("complaint")
        return "; ".join(bits) or None

    def _summary(self, u: Understanding):
        parts = []
        if u.wants:
            parts.append(f"Customer request: \"{u.wants}\"")
        if u.what_happened:
            parts.append(f"Situation: \"{u.what_happened}\"")
        if u.action_required:
            parts.append(f"Suggested next action: {u.action_required}")
        if u.missing_information:
            parts.append("Outstanding: " + " | ".join(u.missing_information[:3]))
        dl = [d for d in u.deadlines if d.is_deadline_cue]
        if dl:
            parts.append("Possible deadline (pending Admin review): " + "; ".join(f"\"{d.phrase}\"" + (f" -> {d.resolved_date}" if d.resolved_date else " (not resolved)") for d in dl[:2]))
        if u.attention_reason:
            parts.append("Why it needs attention: " + u.attention_reason)
        if u.labels:
            parts.append("Classified as " + ", ".join(l.label for l in u.labels) + ".")
        return " ".join(x if x.endswith((".", "!", "?", "\"")) else x + "." for x in parts)[:1500] or None

    # ---- optional LLM refinement ---------------------------------------------------------------
    def _llm_refine(self, u: Understanding, last: _Msg) -> Understanding:
        schema = {"type": "object", "additionalProperties": False, "properties": {
            "wants": {"type": ["string", "null"]}, "what_happened": {"type": ["string", "null"]},
            "action_required": {"type": ["string", "null"]},
            "labels": {"type": "array", "items": {"type": "string", "enum": list(LABELS)}},
            "evidence_quote": {"type": ["string", "null"]}},
            "required": ["wants", "what_happened", "action_required", "labels", "evidence_quote"]}
        user = "<<<EMAIL>>>\n" + normalize(last.new)[:4000] + "\n<<<END>>>"
        try:
            out = self.llm.complete_json(SYSTEM_PROMPT, user, schema)
            from .validate import validate_llm_output
            ok, clean, notes = validate_llm_output(out, normalize(last.new))
        except Exception as e:  # noqa: BLE001
            u.findings.append(Finding(kind="low_confidence", detail=f"Local LLM step skipped ({type(e).__name__}); showing the semantic-analysis result."))
            return u
        if ok:
            if clean.get("wants"):
                u.wants = clean["wants"]
            if clean.get("what_happened"):
                u.what_happened = clean["what_happened"]
            if clean.get("labels"):
                keep = {l.label: l for l in u.labels}
                u.labels = [keep.get(l) or LabelScore(label=l, score=0.5, evidence=None) for l in clean["labels"][:3]]
            u.summary = self._summary(u)
        for n in notes:
            u.findings.append(Finding(kind="low_confidence", detail=n))
        return u

    def _empty(self, lang, why):
        return Understanding(provider=self.emb.name, model=self.model_name, processing_version=PROCESSING_VERSION, language="unknown",
                             findings=[Finding(kind="low_confidence", detail=why)], needs_human_review=True, review_reasons=[why])
