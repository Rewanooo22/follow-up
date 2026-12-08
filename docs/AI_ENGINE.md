# AI email-understanding engine: architecture, setup, limits

The engine is a background analysis step. It is not a chatbot and has no chat interface. It reads already-filtered email text
and returns validated suggestions. It cannot send, approve, close, assign or write anywhere.

## Flow
MIME parse (existing intake) -> point-B filter: EXCLUSION first, then MASKING (existing `filters.apply_filter`; proposed
precedence D31, needs approval) -> normalise (Arabic digits, diacritics) -> quoted/forward split -> injection screening ->
semantic + rule analysis -> thread logic -> deterministic dates -> pydantic validation (`extra="forbid"`) -> application code
stores one `email_understanding` row -> dashboard panel "AI suggestions". Business rules, state changes and deadlines stay in
the existing deterministic code. All deadlines remain PENDING_ADMIN_REVIEW (C7); V4 gate untouched.

## Modules (app/understanding/)
schema.py (output contract) | text.py | safety.py | dates.py | extract.py | labels.py (few-shot exemplars, no training) |
providers.py (EmbeddingProvider, LLMProvider, loopback-only Ollama adapter, lexical fallback) | engine.py (pure function) |
validate.py (LLM output grounding) | attachments.py | store.py (the only code that touches the DB) | web_patch.py (routes).
Separable integration: `migrations/0050_understanding.sql`, `templates/_ai_insights.html`, `understanding/`, 2 lines in web.py,
1 include line in case_detail.html (see docs/ai-integration.patch). No CSS was changed; it reuses existing classes, so it merges with the redesign.

## Safety properties (each has a test in tests/test_understanding.py)
No DB or network handle in the engine; schema has no action fields; LLM host must be loopback; LLM text is dropped unless
grounded in the email; email text is data (injection sentences are flagged and excluded from extraction); sensitive values are
masked before analysis and never appear in output, audit or logs; audit rows hold no email text; engine failure leaves the case
page and all core features working; AI is off unless `FU_AI_ENABLED=1`; stored rows cannot be deleted by the app.

## Setup (offline after first download)
    pip install -r requirements.txt -r requirements-ai.txt
    python scripts/fetch_models.py            # one-time download of the pinned e5-small files (needs internet once)
    FU_AI_ENABLED=1 ./start.sh                # omit the variable to keep AI off
    python benchmark/build_dataset.py && python benchmark/run_benchmark.py --split test
If the model files are missing the engine falls back to the model-free lexical baseline and labels the provider accordingly.
Optional LLM (not exercised on the build machine): run Ollama on 127.0.0.1, pick a model from docs/AI_RESEARCH.md, build
`Engine(embedder, cfg, llm=OllamaLLM("qwen3:4b"))`, and run the benchmark BEFORE adopting it.

## Known limits
Accuracy below thresholds (benchmark/RESULTS.md). No real LLM was run. Mixed Arabic/English is the weakest slice. Person
extraction misses names without honorific or signature cue. Egyptian dialect coverage in date rules is partial (no Hijri dates,
no holiday calendar, no timezone conversion). Persistence is SQLite like the rest of the existing project; the brief's
PostgreSQL target is a project-level decision not made here. Confidence is a heuristic, not calibrated.
