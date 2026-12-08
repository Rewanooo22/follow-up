"""Mail sources. ONLY a local folder of synthetic .eml files is implemented.

GmailSource is a stub. It is not connected, holds no credentials, and raises if used. Connecting Gmail is a
separate phase (Phase 2: gmail.readonly) that needs Rory's explicit approval (R4, C14, C20). Zoho is never accessed (R2).
"""
import os
from dataclasses import dataclass
from datetime import datetime, timezone


class NotConnected(RuntimeError):
    pass


@dataclass
class RawMessage:
    provider_id: str      # unique id of this delivery copy at the source
    raw: bytes
    received_utc: datetime


class FolderSource:
    """Reads *.eml files from a local directory. The file name is the provider id. Never leaves the machine."""
    name = "local-folder"

    def __init__(self, path: str):
        self.path = path

    def fetch(self):
        if not os.path.isdir(self.path):
            raise FileNotFoundError(self.path)
        for fn in sorted(os.listdir(self.path)):
            if fn.lower().endswith(".eml"):
                fp = os.path.join(self.path, fn)
                with open(fp, "rb") as f:
                    raw = f.read()
                mtime = datetime.fromtimestamp(os.path.getmtime(fp), tz=timezone.utc)
                yield RawMessage(provider_id=f"file:{fn}", raw=raw, received_utc=mtime)


class GmailSource:
    """STUB. Not implemented on purpose."""
    name = "gmail"

    def __init__(self, *a, **k):
        raise NotConnected("Gmail is not connected. Phase 2 needs Rory's separate approval (gmail.readonly only).")

    def fetch(self):  # pragma: no cover
        raise NotConnected("Gmail is not connected.")
