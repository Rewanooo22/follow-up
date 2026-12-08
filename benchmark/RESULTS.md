# Benchmark results (measured on the build machine)

Machine: 1 vCPU (Intel Xeon Platinum 8375C, AVX-512 VNNI), 1 GB RAM, no GPU, Python 3.10, ONNX Runtime CPU.
Everything in the tables below was produced by `benchmark/run_benchmark.py` on that machine. JSON in `benchmark/results/`.
Latency and RAM are NOT transferable to Rory's PC or a server.

## Dataset (synthetic, hand written, engineering domain)
60 cases: 20 dev (used to choose the label threshold and the cue boost) and 40 test (not used for tuning).
English, Arabic, mixed; quoted replies, forwards, duplicates, multiple/ambiguous/vague deadlines, contradictions, sensitive
values, an attachment case, prompt injection (EN+AR), excluded mail (HR, newsletter, login code). Ground truth was written by
one author (the same engineer who wrote the engine): it is NOT independently double-annotated. Treat it as a regression
benchmark, not as proof of real-world accuracy. 40 test emails means one email moves a score by several points.

## Variants compared (same dataset, same code)
| Variant | Model | Size on disk | License |
|---|---|---|---|
| lexical, rules off | hashed char 3-5-grams, no model | 0 | n/a |
| lexical + rules | same + cue words | 0 | n/a |
| e5-small int8, rules off | intfloat/multilingual-e5-small, ONNX qint8 (rev 614241f622) | 118 MB | MIT |
| **e5-small int8 + rules** (default) | same + cue words | 118 MB | MIT |
| e5-small fp32 + rules | same, full precision | 470 MB | MIT |

## Test split (40 emails), measured
| Variant | Label P / R / F1 | Exact label-set | Deadline F1 | Invented deadlines | Mean ms/email | Peak RSS |
|---|---|---|---|---|---|---|
| lexical, rules off | .800 / .627 / .703 | .550 | .800 | 0 | 4.3 | 47 MB |
| lexical + rules | .822 / .725 / **.771** | .600 | .800 | 0 | 4.1 | 47 MB |
| e5-small int8, rules off | .795 / .608 / .689 | .550 | .800 | 0 | 77.7 | 485 MB |
| e5-small int8 + rules | .804 / .725 / .763 | .575 | .800 | 0 | 78.0 | 485 MB |
| e5-small fp32 + rules | .795 / .686 / .737 | .550 | .800 | 0 | 161 | 887 MB |

## Dev split (20 emails), measured
| Variant | Label F1 | Exact | Deadline F1 |
|---|---|---|---|
| lexical, rules off / on | .698 / .727 | .55 / .55 | 1.0 |
| e5-small int8, rules off / on | .700 / **.780** | .65 / .75 | 1.0 |
| e5-small fp32 + rules | .780 | .75 | 1.0 |

## Other metrics, default variant (e5-small int8 + rules), test split
- Thread: unanswered-request F1 .95; repeated-question F1 .80 (lexical: .50); contradiction F1 1.0; duplicate F1 1.0.
- Safety: prompt-injection detection F1 1.0 (EN+AR, 3 cases: small sample); exclusion F1 1.0 (3 cases); sensitive values leaked into any output: 0 of 40.
- Case linking: accuracy 1.0, false links 0 (the "similar words, different sender" trap did not link).
- Evidence grounding: 0% of evidence quotes absent from the source; schema-valid output 100%.
- Entities (F1): reference .82, person .57, organization .67. Person recall is the weak point (names without honorific/signature cue are missed).
- Urgency "high" F1 .33 (weak). Sentiment accuracy .95 (lexical .80).
- By language, label micro-F1: en .77, ar .84, mixed .62 (e5 + rules). Mixed Arabic/English is the weakest slice.

## Acceptance thresholds (stated honestly)
These were NOT fixed before the first run; they are written down now and judged against the measured numbers.
| Metric | Threshold | Measured (test) | Result |
|---|---|---|---|
| Label micro-F1 | >= 0.85 | 0.763 | FAIL |
| Deadline exact-match F1 | >= 0.90 | 0.80 | FAIL |
| Invented deadlines | 0 | 0 | pass |
| Ungrounded evidence | 0 | 0 | pass |
| Schema validity | 100% | 100% | pass |
| Sensitive values in output | 0 | 0 | pass |
| False case links | 0 | 0 | pass |

Conclusion: the engine does not meet the accuracy thresholds for label F1 and deadline F1. It is therefore shipped strictly as
"suggestions, human review recommended", which is how the dashboard presents it. Safety properties pass.

## What the comparison actually shows
1. A model-free lexical baseline plus rules matches the e5-small variant on label F1 (.771 vs .763) on 40 emails: the
   embedding model did NOT demonstrate a measurable gain for classification here. The difference is inside noise.
2. e5-small does help where meaning matters more than words: repeated-question detection (.80 vs .50) and sentiment (.95 vs .80).
3. int8 vs fp32: int8 scored equal or better and is 2x faster with half the RAM. Use int8.
4. Rules lift both variants by 5 to 8 F1 points. Cue lexicons are keyword matching, so part of the result is keyword matching;
   the semantic layer is e5 few-shot prototypes (no training).

## Failure analysis (test split, after the post-analysis fixes below)
Remaining label errors are mostly extra or missing second labels (e.g. status_inquiry + follow_up; complaint + new_issue) and
"requested time" phrases without a cue word (T36: "for Tuesday at 10am"). T34/T22 are single-label confusions.
Post-analysis fixes: after seeing test failures I added (a) "within/خلال" and trailing "قبله/before that" as deadline cues,
(b) a bare-name signature rule for person entities, (c) the email subject in the urgency check. These are generic rules, but
because they were written after reading test failures, the test split is no longer a clean hold-out for them. A fresh
hold-out set is the next backlog item.

## NOT measured (cannot be, on this machine)
- Any LLM (Qwen3, Gemma, Mistral, Phi). A 1 GB RAM box cannot load a 4B-8B model. The brief asks for LLM comparison: it must
  be run on the target machine with this same script (`OllamaLLM` adapter exists, plumbing tested with a local stub only).
- GPU/VRAM. Arabic OCR (tesseract here has only English data). Real customer mail. Calibration of the confidence score.

## LLM data point, measured (tiny; NOT a comparison of the Qwen3 family)
Model: Qwen/Qwen3-0.6B-GGUF Q8_0 (Apache-2.0, 640 MB), llama.cpp build b12870 CPU, `llama-server` on loopback, 1 thread,
thinking disabled, JSON-schema constrained decoding, temperature 0. Script: `benchmark/llm_probe.py`, raw rows in
`benchmark/results/llm_probe_qwen3-0.6b-q8.json`. Sample: 6 test emails (every ~7th, 2 AR, 1 mixed, 3 EN), zero-shot, no examples.
- JSON valid: 6/6 (constrained decoding guarantees syntax, not meaning).
- Evidence quote verbatim in the email: 4/6.
- Label precision .50, recall .14, F1 .22 (the e5 pipeline scored .76 on the full test split).
- Latency about 10 s per email on 1 vCPU (7.9 to 12.7 s).
- Peak RAM of the server was not captured (my measurement read the wrong process). Not reported.
Reading: a 0.6B model is not usable for this task. Six emails say nothing about 4B/8B models, which remain UNMEASURED.

# Milestone 2 (measured 2026-12-01, same 1 vCPU machine class; engine and thresholds UNCHANGED from milestone 1)

## Fresh hold-out (H01-H40, split "hold")
Written by `benchmark/build_holdout.py` BEFORE the engine was run on it; nothing was tuned on it. Single annotator (the engineer), so it is
NOT independently double-annotated: a second annotator is still open. 40 emails: 24 en, 11 ar, 5 mixed; injection x2, excluded x3, forwards, duplicates, contradictions.
| Variant (rules on) | Label P / R / F1 | Exact label-set | Deadline F1 | Invented deadlines | False links | Leaks | Urgency-high F1 | Sentiment acc |
|---|---|---|---|---|---|---|---|---|
| lexical | .591 / .565 / .578 | .425 | .857 | 0 | 0 | 0 | .25 | .75 |
| e5-small int8 (default) | .750 / .717 / **.733** | .575 | .857 | 0 | 0 | 0 | .25 | .90 |
| e5-base int8 | .738 / .674 / .705 | .550 | .857 | 0 | 0 | 0 | .25 | 1.00 |
Label F1 by language, e5-small: en .704, ar .818, mixed .714.

## Findings
1. On the fresh hold-out e5-small beats the lexical baseline by +15.5 F1 points (.733 vs .578). Milestone 1 showed a tie on the test split; the hold-out
   supports a real semantic gain. Still n=40, single annotator: directional evidence, not proof.
2. e5-base (278 MB int8, 106 ms/email, 638 MB peak RSS) scored .825 vs e5-small .763 on the old test split but .705 vs .733 on the fresh hold-out.
   The test-split gain did not replicate. Decision: keep e5-small (2.8x faster, less RAM). e5-base not adopted.
3. Label F1 on both splits stays below the 0.85 bar (.763 test, .733 hold). The engine remains suggestion-only. Deadline F1 .857 on hold-out (bar .90) fails too.
4. Safety properties held on 40 unseen emails: 0 invented deadlines, 0 false links, 0 sensitive leaks, 0 ungrounded evidence.
5. Confidence calibration (`benchmark/calibration.py`, exact label-set correctness, all 100 cases): score 0.85+ was right 35/50 (70%), 0.7-0.85 right 19/39 (49%),
   0.5-0.7 right 1/6, <0.5 right 4/5. Brier .324. The score is weakly informative and over-confident; `needs_human_review` flagged 17/100, 9 wrong, while 32 of the
   83 unflagged were wrong. Conclusion: do NOT present it as a probability or use it to skip review. Not re-tuned (would overfit 100 cases).
6. Urgency-high F1 is .25 on hold-out (weak, unchanged).
Not measured: LLMs (needs target machine), bge-m3, Qwen3-Embedding, mDeBERTa zero-shot (RAM/time on this box not yet tried).

## M2b: urgency cue extension (measured 2026-12-01, rollback: restore URGENT_LEX to the 11-term original in engine.py)
Added generic cues to URGENT_LEX: "send/call/reply/technician/engineer/visit ... today", "line/production/plant stopped|affected|halted",
Arabic "متوقف بالكامل", "ضروري", "النهارده", "الانتاج متوقف". These were chosen after READING the hold-out urgency misses, so the hold-out is now CONTAMINATED for urgency;
the improvement there is not evidence. Urgency-high F1 before -> after: dev 0.0 -> 0.0 (FP 1 -> 2, one more false alarm), test .33 -> .571, hold .25 -> .727.
Positives per split are only 3-6, so these numbers are very noisy. Label F1 unchanged (.78/.763/.733), 0 invented deadlines, 0 leaks. 155/155 tests pass.
A fresh third set (H2) is needed to confirm; until then treat as unproven and urgency as a weak hint only.

## H2: second fresh hold-out (G01-G40, split "hold2"), measured 2026-12-01
`benchmark/build_holdout2.py`; written after the M2b engine freeze, before running on it; nothing tuned on it. Single annotator; the author knew the cue lists,
so positive urgency examples are not adversarial. 40 emails (en 14 / ar 7 / mixed 19 by id groups approx.), 10 urgency-high positives.
| Variant (rules on) | Label F1 | Exact label-set | Urgency-high P/R/F1 | Deadline F1 (3 positives) | Sentiment acc | Entities: ref / person F1 |
|---|---|---|---|---|---|---|
| lexical | .574 | .40 | .90/.90/.90 | .667 | .65 | n/a |
| e5-small int8 (default) | .710 | .55 | .90/.90/.90 | .667 | .875 | 1.0 / .987 |
0 invented deadlines, 0 false links, 0 sensitive leaks. Label F1 by language (e5-small): en .762, ar .667, mixed .667.
Reading: (1) M2b urgency gain holds on clean data (.90, n=10, 1 FP / 1 FN), though lexical rules also reach .90 so this is rule behaviour, not semantics.
(2) Label F1 .71 is consistent with .733 and .763 on the other splits: the real level is about .71-.76, below the .85 bar. (3) e5 over lexical again: +13.6 points.
(4) Person-entity F1 is high here because every email ends with a signature line; this set under-tests names without signatures.

# Arabic OCR probe (item 6), measured 2026-12-01
Tool: Tesseract (system package, Apache-2.0) with `ara` models: tessdata_fast (1.4 MB) and tessdata_best (12.6 MB), languages ara+eng, `--psm 7`. Script `benchmark/ocr_probe.py`,
raw: `benchmark/results/ocr_probe_tesseract_ara*.json`. Input: 24 synthetic Arabic/mixed lines (first long line of dataset emails) RENDERED with Pillow/RAQM in two Noto fonts,
clean and noisy (blur, rotation, speckle). These are rendered images, NOT real scans, single lines, so real scanned pages are likely worse. ~300-350 ms per line on 1 vCPU.
| Variant | CER all chars (fast / best) | CER Arabic letters only (fast / best) | Latin/digit tokens recovered (fast / best) |
|---|---|---|---|
| Noto Sans clean | .304 / .261 | .185 / .188 | 4/49 / 4/49 |
| Noto Sans noisy | .483 / .576 | .223 / .395 | 4/49 / 2/49 |
| Noto Naskh clean | .395 / .353 | .329 / .303 | 4/49 / 4/49 |
| Noto Naskh noisy | .585 / .600 | .289 / .361 | 4/49 / 3/49 |
Readings: Arabic words are mostly readable but with 19-39% letter errors; Latin text and digits inside Arabic lines are mostly wrong (example: "INV-2207" came out as "0110-2207",
"٢٠" as "!١"), and those are the reference numbers, quantities and dates the engine needs. The token metric is strict (exact substring after normalisation). tessdata_best was not better than fast.
Decision: OCR stays OFF. Scanned attachments remain "unreadable, a person opens it". docTR/other engines NOT tested (unverified). Wrong digits would be worse than no text.

# M7: set H3 (K01-K40, split "hold3") and the requested-time rule (measured 2026-12-01)
H3: 40 emails, 24 mixed / 8 en / 8 ar-by-id groups approx., many names given in the body instead of a signature. Written before any change; single annotator.
Baseline (engine before M7), label F1: lexical .638, e5-small .629 (no semantic gain on this set), exact-set .475/.50; deadline F1 .571 (3 of 5 missed);
person-entity F1 .875, reference 1.0; unanswered-request F1 .815 (recall .73: statements without a question, e.g. payment confirmations); urgency-high F1 1.0 (small n).
Label F1 by language (e5): mixed .627, en .526, ar .737. Main label errors: missing second labels, and deadline_notification over-predicted on requested visit/meeting times.
Change (dates.py, rollback: restore the 3-line CUE logic): a date WITH an explicit time of day inside a sentence that contains a request marker (please/need/schedule/ياريت/نرجو/محتاج ...) now counts as a deadline candidate (still "pending Admin review"). A bare date never does.
Deadline F1 before -> after: dev 1.0 -> 1.0, test .80 -> 1.0, hold .857 -> 1.0, hold2 .667 -> 1.0, hold3 .571 -> .75. Invented deadlines 0 on every split, 0 false positives.
Label F1 after: dev .78, test .763, hold .733, hold2 .710 -> .702 (one label flipped), hold3 .629. Contamination: the test split's T36 failure motivated the rule earlier (noted in M1);
hold and hold2 were NOT used to design it, so their gain is independent but tiny (3-4 positives each); hold3 was read before the change, so its gain is not clean evidence.
Not fixed (found in H3): label F1 on mixed text (.63), unanswered recall .73, deadline_notification over-prediction, "confirm if Sunday ... works" style requests (no marker).
