"""Strict output schema. Everything the engine returns is validated against these models.

The engine is an ANALYSIS ASSISTANT. Nothing here is a verified fact and nothing here triggers an action:
there is deliberately no field that sends, approves, closes, assigns or authorises anything.
"""
from __future__ import annotations
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field

LABELS = ("customer_request", "complaint", "follow_up", "status_inquiry", "new_issue", "information_request",
          "document_submission", "deadline_notification", "payment_related", "other")
LabelName = Literal[LABELS]  # type: ignore[valid-type]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(Strict):
    message_index: int = Field(ge=0)
    text: str = Field(max_length=600)       # exact substring of the (masked) message the fact came from


class LabelScore(Strict):
    label: LabelName
    score: float = Field(ge=0, le=1)
    evidence: Optional[Evidence] = None


class DeadlineCandidate(Strict):
    """A date phrase found in the text. ALWAYS pending Admin review (C7). Never a confirmed deadline."""
    phrase: str
    kind: Literal["explicit_date", "explicit_datetime", "relative", "vague", "time_only"]
    is_deadline_cue: bool                    # a cue word (by, before, until, قبل, حتى ...) governs the phrase
    resolved_date: Optional[str] = None      # ISO date, only when unambiguous or clearly flagged
    resolved_time: Optional[str] = None      # HH:MM
    anchor_date: Optional[str] = None        # date used to resolve a relative phrase (message date)
    ambiguity: list[str] = []
    confidence: float = Field(ge=0, le=1)
    evidence: Evidence
    status: Literal["PENDING_ADMIN_REVIEW"] = "PENDING_ADMIN_REVIEW"


class Entity(Strict):
    kind: Literal["person", "organization", "department", "reference", "email", "phone", "amount"]
    value: str
    evidence: Evidence


class CaseLink(Strict):
    strength: Literal["strong", "probable", "weak_suggestion"]
    signals: list[str]
    case_ref: Optional[str] = None
    message_index: Optional[int] = None
    note: str = ""


class ThreadMessage(Strict):
    index: int
    sender: str
    role: Literal["customer", "staff", "unknown"]
    sent: Optional[str] = None
    new_text_chars: int
    quoted_chars: int
    forwarded: bool
    duplicate_of: Optional[int] = None
    labels: list[LabelScore] = []


class Finding(Strict):
    kind: Literal["unanswered_request", "repeated_question", "missing_info_supplied", "contradiction",
                  "prompt_injection_suspected", "excluded", "attachment_unreadable", "low_confidence",
                  "possible_duplicate", "language_mixed"]
    detail: str
    evidence: list[Evidence] = []


class Understanding(Strict):
    schema_version: Literal["1"] = "1"
    ai_generated: Literal[True] = True       # label for the UI: a suggestion, not a verified fact
    provider: str
    model: str
    processing_version: str
    language: Literal["en", "ar", "mixed", "unknown"]
    excluded: bool = False
    exclusion_category: Optional[str] = None
    labels: list[LabelScore] = []
    wants: Optional[str] = None
    what_happened: Optional[str] = None
    action_required: Optional[str] = None
    missing_information: list[str] = []
    waiting_for_response: Optional[bool] = None
    attention_reason: Optional[str] = None
    sentiment: Optional[Literal["negative", "neutral", "positive"]] = None
    urgency: Optional[Literal["low", "normal", "high"]] = None
    urgency_reasons: list[str] = []
    entities: list[Entity] = []
    deadlines: list[DeadlineCandidate] = []
    case_links: list[CaseLink] = []
    thread: list[ThreadMessage] = []
    findings: list[Finding] = []
    summary: Optional[str] = None
    confidence: float = Field(ge=0, le=1, default=0.0)
    needs_human_review: bool = True
    review_reasons: list[str] = []
    masked_counts: dict[str, int] = {}
