# Benchmark candidate local models on your own computer

What it does: runs four local LLMs (Qwen3-4B, Qwen3-8B, Phi-4-mini, Mistral-7B) and two embedding models (bge-m3, Qwen3-Embedding-0.6B)
on the project's SYNTHETIC email benchmark, next to the current default (multilingual-e5-small), and writes one results file.
Nothing is sent anywhere: the script talks only to Ollama on your own computer (127.0.0.1) and refuses any other address.
It uses no paid service, does no training, and never touches email. All benchmark emails are invented.

## Before you start
1. Python 3.10 or newer (https://www.python.org/downloads/).
2. Ollama installed and running (https://ollama.com/download). The script does not install it for you.
3. Free disk space. Downloads (sizes as listed on ollama.com): qwen3:4b 2.5 GB, qwen3:8b 5.2 GB, phi4-mini 2.5 GB, mistral:7b 4.4 GB, bge-m3 1.2 GB,
   qwen3-embedding:0.6b (size not verified), plus about 0.6 GB for the e5 reference from huggingface.co. The script lists what it will download and asks first.
   The 8B and 7B models need a lot of memory. If your computer is small, run only the small ones (see "Smaller run").

## Run it (Windows)
Double-click `RUN_BENCHMARK_ON_MY_PC.bat`, or in a terminal in the project folder: `RUN_BENCHMARK_ON_MY_PC.bat`.
macOS/Linux: `./RUN_BENCHMARK_ON_MY_PC.sh`.

## Smaller or faster run
`RUN_BENCHMARK_ON_MY_PC.bat --llms qwen3:4b,phi4-mini --embedders bge-m3 --n 20`
Use `--no-pull` to use only models you already have, `--yes` to skip the download question. A full run can take a long time on a laptop without a GPU
(minutes per model at least; this is not measured on your machine, the script prints each step and timings).

## What comes back
The last line prints the path of `benchmark\results\PC_RESULTS_<date-time>.json`. Send that one file back. It contains: your OS, CPU count, RAM and GPU as
the computer reports them, per-model scores and speed, and notes. It does not contain your name or any email.
Models that did not download or could not run are listed as unmeasured, never filled in.

## Licences (from each model's Hugging Face card, checked 2026-12-01; the Ollama files are converted copies of these)
Qwen3-4B, Qwen3-8B: Apache-2.0. Phi-4-mini-instruct: MIT. Mistral-7B-Instruct-v0.3: Apache-2.0. bge-m3: MIT. Qwen3-Embedding-0.6B: Apache-2.0.
multilingual-e5-small (reference): MIT.

## How to read the results
- LLM rows score the model alone (labels only) against our hand-written answers; the e5-small row is the current engine (with its rules), on the same emails.
- Embedding rows run the full engine with that model but with thresholds tuned for e5-small, so they may understate a model that needs its own thresholds.
- Ground truth was written by one person: treat scores as a comparison on a small synthetic set, not as real-world accuracy.
- A model only replaces the default if it is clearly better, runs fast enough on the target machine, and keeps all safety checks (no invented dates, no invented quotes).
