# Local email-understanding: research notes

Scope: existing, pre-trained, publicly available models only. No training, no fine-tuning, no AI APIs, no chat interface.
Status labels: VERIFIED = I fetched the source in this run. NOT VERIFIED = recalled, must be checked before relying on it.

## Verified facts (fetched 2026-12-01 from the Hugging Face API, https://huggingface.co/api/models/<repo>)
| Model | License (card metadata) | Params | Notes |
|---|---|---|---|
| Qwen/Qwen3-0.6B, 1.7B, 4B, 8B | Apache-2.0 | 0.75B / 2.0B / 4.0B / 8.2B | ungated; Qwen3-0.6B-GGUF (Q8_0) exists |
| Qwen/Qwen2.5-7B-Instruct | Apache-2.0 | 7.6B | ungated |
| mistralai/Mistral-7B-Instruct-v0.3 | Apache-2.0 | 7.2B | ungated |
| mistralai/Mistral-Nemo-Instruct-2407 | Apache-2.0 | 12.2B | ungated |
| microsoft/Phi-4-mini-instruct | MIT | 3.8B | ungated |
| google/gemma-3-4b-it, 12b-it | "gemma" license (custom terms) | 4.3B / 12.2B | gated: manual acceptance; read the Gemma terms before commercial use |
| meta-llama/Llama-3.1-8B-Instruct | llama3.1 community license | 8.0B | gated; not preferred |
| intfloat/multilingual-e5-small / base | MIT | 118M / 278M | e5-small is the integrated embedder |
| BAAI/bge-m3 | MIT | ~568M (not reported by API) | candidate embedder, not benchmarked here |
| Qwen/Qwen3-Embedding-0.6B | Apache-2.0 | 596M | candidate embedder, not benchmarked here |
| urchade/gliner_multi-v2.1 | Apache-2.0 | n/a | candidate zero-shot NER, not benchmarked here |
| MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7 | MIT | ~280M | candidate zero-shot classifier, not benchmarked here |
Primary papers confirmed to exist (titles checked on arXiv): Qwen3 Technical Report (2505.09388); Multilingual E5 Text Embeddings
(2402.05672); M3-Embedding / BGE-M3 (2402.03216); Gemma 3 Technical Report (2503.19786); Phi-4 Technical Report (2412.08905).
Repos reachable: github.com/ollama/ollama, github.com/ggml-org/llama.cpp, github.com/urchade/GLiNER, github.com/microsoft/presidio.
I did NOT read the papers' benchmark tables in this run, so no published Arabic or classification score is quoted here.

## Candidate roles (a lightweight pipeline, no duplication)
| Task | Chosen now | Why | Alternatives to benchmark next |
|---|---|---|---|
| Embeddings / similarity / few-shot labels | multilingual-e5-small int8 (MIT, 118 MB, 485 MB RAM, 78 ms/email on 1 vCPU) | runs on this box, multilingual incl. Arabic by design (paper above) | e5-base, bge-m3, Qwen3-Embedding-0.6B |
| Meaning extraction / summaries | deterministic extractive templates (always on) + OPTIONAL local LLM via Ollama/llama.cpp | the LLM cannot run here; its output is grounding-checked and fully optional | Qwen3-4B/8B (Apache-2.0), Phi-4-mini (MIT), Mistral-7B-v0.3, Qwen2.5-7B; Gemma 3 only after license review |
| Dates / deadlines | deterministic rules (EN/AR), never an LLM | exactness and no invention | none needed |
| NER | rules (honorific, greeting, signature, suffix) | no model fits memory budget needed | GLiNER multi v2.1 (Apache-2.0), xlm-roberta NER models |
| PII masking | existing project filters (Luhn card, IBAN, Egyptian ID, labelled accounts) before any analysis | already tested | Presidio (MIT, English-centred; Arabic support NOT VERIFIED) |
| Attachments | pdfplumber, python-docx, openpyxl | read-only parsers | Tesseract OCR with Arabic data (here only English data is installed), docTR, PaddleOCR: NOT VERIFIED for Arabic |
| Threading | headers (In-Reply-To, ids), explicit case ids, shared reference numbers, same sender + subject; embeddings only as a "weak suggestion" | never merge by keyword similarity | none |
| Engineering-domain models | none adopted | no existing public model shown measurable value on the benchmark | revisit with real vocabulary |

## Hardware (estimates are NOT measurements)
Measured: 1 vCPU / 1 GB RAM box runs e5-small int8 (485 MB peak, 78 ms/email) and the whole pipeline.
Estimated, NOT measured here (rules of thumb: Q4 GGUF weights about 0.55 GB per billion parameters plus KV cache and runtime):
- Rory's development PC (unknown specs): 16 GB RAM, CPU only: Qwen3-4B Q4 (~2.5 GB) is feasible at a few tokens/s; 8B Q4 (~5 GB) feasible but slow on CPU; a GPU with 8 GB VRAM would make 4B-8B interactive. She must run the benchmark there.
- Low-cost future server: 8 vCPU / 16 GB RAM, no GPU: embeddings + a 4B model for background (non-interactive) analysis of a few hundred emails per day is plausible, at tens of seconds per email. NOT VERIFIED.
- Arabic and mixed quality must not be traded for speed: the plan is to prefer a larger model (Qwen3-8B class) on the server if the benchmark shows a gain over 4B on the Arabic/mixed slices.
