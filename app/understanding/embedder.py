"""Local multilingual sentence embedder (ONNX Runtime, CPU). No network at run time.

Model: intfloat/multilingual-e5-small, revision pinned in models.lock.json, MIT licence.
Weights are downloaded once by scripts/fetch_models.py and then read from disk only.
"""
from __future__ import annotations
import os
from pathlib import Path
import numpy as np


class Embedder:
    def __init__(self, model_dir: str | os.PathLike, onnx_name: str = "model_qint8_avx512_vnni.onnx", max_len: int = 256):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        d = Path(model_dir)
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, (os.cpu_count() or 1))
        self.sess = ort.InferenceSession(str(d / onnx_name), so, providers=["CPUExecutionProvider"])
        self.tok = Tokenizer.from_file(str(d / "tokenizer.json"))
        self.tok.enable_truncation(max_len)
        self.tok.enable_padding()
        self.names = {i.name for i in self.sess.get_inputs()}
        self.onnx_name = onnx_name

    def encode(self, texts: list[str], kind: str = "query") -> np.ndarray:
        """kind: 'query' or 'passage' (E5 requires these prefixes)."""
        texts = [f"{kind}: {t}" for t in texts]
        out = []
        for i in range(0, len(texts), 8):
            enc = self.tok.encode_batch(texts[i:i + 8])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self.names:
                feed["token_type_ids"] = np.zeros_like(ids)
            h = self.sess.run(None, feed)[0]
            m = mask[..., None].astype(np.float32)
            v = (h * m).sum(1) / m.sum(1)
            v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
            out.append(v)
        return np.vstack(out)
