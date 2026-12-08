"""Grounding check for LLM output. A field survives only if it is verbatim in the email (quotes) or contains no
digits/dates that the email does not contain. Anything else is dropped and reported, never trusted."""
from __future__ import annotations
import re
from .schema import LABELS

_NUM = re.compile(r"\d+")


def validate_llm_output(out: dict, source: str):
    notes, clean = [], {}
    if not isinstance(out, dict):
        return False, {}, ["LLM output was not an object"]
    allowed = {"wants", "what_happened", "action_required", "labels", "evidence_quote"}
    extra = set(out) - allowed
    if extra:
        notes.append("LLM output had unexpected fields that were ignored: " + ", ".join(sorted(extra)))
    q = out.get("evidence_quote")
    if q and q not in source:
        notes.append("LLM evidence quote is not in the email: LLM text fields were dropped")
        return False, {}, notes
    for k in ("wants", "what_happened"):
        v = out.get(k)
        if isinstance(v, str) and v.strip():
            nums = set(_NUM.findall(v)) - set(_NUM.findall(source))
            if nums:
                notes.append(f"LLM field '{k}' contained numbers not present in the email and was dropped")
            else:
                clean[k] = v.strip()[:500]
    labs = [l for l in (out.get("labels") or []) if l in LABELS]
    if labs:
        clean["labels"] = labs
    return True, clean, notes
