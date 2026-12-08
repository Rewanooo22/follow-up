"""Attachment text extraction with pre-trained, open-source parsers only (pdfplumber/pdfminer, python-docx, openpyxl).
Safe by construction: files are only READ as data (no macros, no external links followed, no rendering engines),
size and page caps apply, and scanned documents are reported as unreadable instead of guessed. OCR is NOT run:
a scanned PDF/image returns an error so a person opens it (OCR candidates are listed in docs/AI_RESEARCH.md)."""
from __future__ import annotations
import io
import os

MAX_BYTES = 10 * 1024 * 1024
MAX_CHARS = 20000


def extract(filename: str, data: bytes) -> dict:
    name = os.path.basename(filename or "attachment")
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    out = {"filename": name, "text": ""}
    if len(data) > MAX_BYTES:
        out["error"] = "file too large for analysis"
        return out
    try:
        if ext == "pdf":
            import pdfplumber
            parts = []
            with pdfplumber.open(io.BytesIO(data)) as pdf:
                for pg in pdf.pages[:30]:
                    parts.append(pg.extract_text() or "")
            out["text"] = "\n".join(parts).strip()
            if not out["text"]:
                out["error"] = "no text layer (scanned?). OCR was not run"
        elif ext == "docx":
            import docx
            d = docx.Document(io.BytesIO(data))
            out["text"] = "\n".join([p.text for p in d.paragraphs] + [c.text for t in d.tables for r in t.rows for c in r.cells]).strip()
        elif ext in ("xlsx", "xlsm"):
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)  # values only, macros never run
            rows = []
            for ws in wb.worksheets[:5]:
                for r in ws.iter_rows(max_row=500, values_only=True):
                    rows.append(" | ".join(str(c) for c in r if c is not None))
            out["text"] = "\n".join(x for x in rows if x).strip()
        elif ext in ("txt", "csv", "md"):
            out["text"] = data.decode("utf-8", "replace")
        else:
            out["error"] = f"unsupported type .{ext}"
    except Exception as e:  # noqa: BLE001 - a corrupt file must never break intake
        out["error"] = f"could not be parsed ({type(e).__name__})"
        out["text"] = ""
    out["text"] = out["text"][:MAX_CHARS]
    return out
