# Technology decision log (AI engine)
| # | Decision | Evidence | Status |
|---|---|---|---|
| T1 | Embedder: multilingual-e5-small, ONNX int8, MIT | measured: 485 MB RAM, 78 ms/email on 1 vCPU; int8 >= fp32 on labels (benchmark/RESULTS.md) | adopted; M2: e5-base no better on fresh hold-out (.705 vs .733), kept; bge-m3, Qwen3-Emb still untested |
| T2 | Dates/deadlines deterministic, never LLM | exactness, no invention; test split deadline F1 .80, invented 0 | adopted |
| T3 | LLM optional behind an adapter, off by default | build box has 1 GB RAM: none measured | pending target-machine benchmark |
| T4 | Keep cue-word rules alongside embeddings | +5 to +8 label F1 in both variants | adopted; M1 test split: lexical ties e5; M2 fresh hold-out: e5 +15.5 F1 over lexical (.733 vs .578), gain supported |
| T5 | No new dependency beyond pydantic, numpy, onnxruntime, tokenizers (+ parsers) | footprint | adopted |
| T6 | Persistence stays SQLite in this build | existing project | open: PostgreSQL is in the brief |
| T7 | Privacy precedence: exclude first, then mask | existing D31 proposal | needs approval |
| T8 | Overall confidence shown only as 'heuristic, not a probability'; never used to skip review | M2 calibration: 0.85+ bucket 70% correct, Brier .324 | adopted (UI wording also added to per-deadline score); recalibration open |
| T9 | bge-m3 (MIT) not benchmarked | HF repo lists fp32 ONNX only (about 2.3 GB); build box has 2 GB RAM | UNVERIFIED, run on target machine; adapter for CLS pooling needed |
| T10 | URGENT_LEX extended with generic cues (M2b) | urgency F1 test .33->.57, dev +1 FP; hold-out contaminated, n=3-6 positives | adopted; H2 fresh set F1 .90 (n=10), rollback in RESULTS.md |
| T11 | Staff-reply and link-candidate wiring in store.py (read-only); role override key `app_role` honoured only for app-built messages | test_staff_replies_and_other_cases_feed_the_analysis; rejected replies do not count; cases/outbox counts unchanged | adopted; rollback: revert store.py _thread_for_case/_known_cases and the one-line engine._prepare change |
| T12 | AI hint column + review action change only email_understanding.review_status (and audit log) | test_cases_list_ai_column_and_review_action: cases/deadlines/outbox unchanged, viewer and bad CSRF refused | adopted; rollback: remove ai-review route, ai_map and the cases.html column |
| T13 | Analysis queue (migration 0051) + CLI worker; no daemon | test_background_queue_dedupe_ratelimit_retry_and_dead; CLI smoke on seeded synthetic DB: 3 queued, 3 done | adopted; rollback: stop using ai-worker (table is inert), migration 0051 can stay |
| T14 | OCR not enabled | tesseract ara fast+best on rendered synthetic lines: Arabic letter CER .19-.39, Latin/digit tokens 2-4 of 49 recovered | rejected for now; docTR untested |
| T15 | Date+time in a request sentence counts as deadline candidate | deadline F1 test .80->1.0, hold .857->1.0, hold2 .667->1.0, hold3 .57->.75; 0 invented; hold3 read before change | adopted; rollback: dates.py REQUEST_MARK block |
| T16 | Laptop benchmark script uses Ollama on loopback for LLMs and embedders (OllamaEmbedder added to providers.py) | stub-server plumbing test + pytest; NO real model run; licences from HF cards 2026-12-01; qwen3-embedding:0.6b tag unverified | adopted for benchmarking only, not wired into the app |
