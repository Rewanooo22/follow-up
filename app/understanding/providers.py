"""Provider-independent adapters. The engine only sees these small interfaces, so a model can be swapped by
configuration without touching application code. Everything here is LOCAL: the LLM adapter refuses any host that is
not loopback, and nothing in this package opens any other network connection."""
from __future__ import annotations
import hashlib
import ipaddress
import json
import re
import time
import urllib.request
from typing import Protocol
import numpy as np


class EmbeddingProvider(Protocol):
    name: str
    version: str
    def encode(self, texts: list[str], kind: str = "query") -> np.ndarray: ...


class LLMProvider(Protocol):
    name: str
    model: str
    def complete_json(self, system: str, user: str, schema: dict) -> dict: ...


class LexicalEmbedder:
    """Model-free baseline: hashed character 3-5-gram TF vectors. Language independent, no semantics.
    Used (a) as the always-available fallback if no embedding model is installed and (b) as the 'no model' baseline."""
    name = "lexical-char-ngram-hash"
    version = "1"
    DIM = 2048

    def encode(self, texts, kind="query"):
        out = np.zeros((len(texts), self.DIM), dtype=np.float32)
        for i, t in enumerate(texts):
            t = " " + re.sub(r"\s+", " ", t.lower()) + " "
            for n in (3, 4, 5):
                for j in range(len(t) - n + 1):
                    h = int(hashlib.md5(t[j:j + n].encode()).hexdigest()[:8], 16)
                    out[i, h % self.DIM] += 1.0
            out[i] = np.sqrt(out[i])
        out /= np.linalg.norm(out, axis=1, keepdims=True) + 1e-9
        return out


class OnnxE5Embedder:
    def __init__(self, model_dir, onnx_name="model_qint8_avx512_vnni.onnx", name="multilingual-e5-small", version=""):
        from .embedder import Embedder
        self._e = Embedder(model_dir, onnx_name)
        self.name, self.version = name, version or onnx_name

    def encode(self, texts, kind="query"):
        return self._e.encode(texts, kind)


def _assert_loopback(host: str):
    h = host.split(":")[0]
    if h == "localhost":
        return
    try:
        if ipaddress.ip_address(h).is_loopback:
            return
    except ValueError:
        pass
    raise ValueError("LLM host must be loopback (localhost / 127.0.0.1 / ::1): no external inference is allowed")


class OllamaLLM:
    """Talks to a local Ollama server (http://127.0.0.1:11434). Not exercised against a real model on the build
    machine (1 GB RAM): see benchmark/RESULTS.md. The HTTP plumbing, validation and retry are tested with a local stub."""
    name = "ollama"

    def __init__(self, model: str, host: str = "127.0.0.1:11434", timeout: float = 120.0, retries: int = 2):
        _assert_loopback(host)
        self.model, self.host, self.timeout, self.retries = model, host, timeout, retries

    def complete_json(self, system, user, schema):
        body = json.dumps({"model": self.model, "stream": False, "format": schema, "options": {"temperature": 0, "seed": 7},
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).encode()
        last = None
        for attempt in range(self.retries + 1):
            try:
                req = urllib.request.Request(f"http://{self.host}/api/chat", data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    raw = json.loads(r.read().decode())
                return json.loads(raw["message"]["content"])
            except Exception as e:  # noqa: BLE001 - retry any transport/parse failure, then surface
                last = e
                time.sleep(min(2 ** attempt, 4) * 0.2)
        raise RuntimeError(f"local LLM unavailable or returned invalid JSON: {type(last).__name__}")


class OllamaEmbedder:
    """Embeddings from a LOCAL Ollama server (loopback only), e.g. bge-m3 or qwen3-embedding. Used only by the benchmark so far.
    No query/passage prefix is added (bge-m3 does not use one). Vectors are L2-normalised."""
    def __init__(self, model: str, host: str = "127.0.0.1:11434", timeout: float = 120.0):
        _assert_loopback(host)
        self.model, self.host, self.timeout = model, host, timeout
        self.name, self.version = f"ollama-embed:{model}", "ollama"

    def encode(self, texts, kind="query"):
        out = []
        for i in range(0, len(texts), 16):
            body = json.dumps({"model": self.model, "input": list(texts[i:i + 16])}).encode()
            req = urllib.request.Request(f"http://{self.host}/api/embed", data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                out.extend(json.loads(r.read().decode())["embeddings"])
        v = np.array(out, dtype=np.float32)
        return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)


class LlamaCppLLM:
    """llama.cpp `llama-server` (OpenAI-compatible endpoint) on loopback. Uses JSON-schema constrained decoding."""
    name = "llama.cpp"

    def __init__(self, model: str, host: str = "127.0.0.1:8080", timeout: float = 300.0, retries: int = 1, max_tokens: int = 220):
        _assert_loopback(host)
        self.model, self.host, self.timeout, self.retries, self.max_tokens = model, host, timeout, retries, max_tokens

    def complete_json(self, system, user, schema):
        body = json.dumps({"model": self.model, "temperature": 0, "seed": 7, "max_tokens": self.max_tokens,
                           "response_format": {"type": "json_schema", "json_schema": {"name": "out", "strict": True, "schema": schema}},
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                           "chat_template_kwargs": {"enable_thinking": False}}).encode()
        last = None
        for attempt in range(self.retries + 1):
            try:
                req = urllib.request.Request(f"http://{self.host}/v1/chat/completions", data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    raw = json.loads(r.read().decode())
                return json.loads(raw["choices"][0]["message"]["content"])
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(0.5)
        raise RuntimeError(f"local LLM unavailable or returned invalid JSON: {type(last).__name__}")
