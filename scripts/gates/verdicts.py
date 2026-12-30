"""Verdict files a gate reads at the next call, written by the tick or the Doctor: gates/<gate>/<subject>, reason inside."""

import json
import time
from typing import Any

from scripts.aicode_tokens import atomic_write
from scripts.gates.log import gates_dir, safe_name


class Verdicts:
    def __init__(self, slug, gate, home=None):
        self.slug, self.gate, self.home = slug, gate, home

    def path(self, subject):
        return gates_dir(self.slug, self.home) / safe_name(self.gate) / safe_name(subject)

    def write(
        self, subject: str, verdict: str, reason: str, now_ms: int | None = None, **fields: Any
    ) -> dict[str, Any]:
        record = {
            "verdict": verdict,
            "reason": reason,
            "at": int(time.time() * 1000) if now_ms is None else now_ms,
            **fields,
        }
        path = self.path(subject)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(record).encode(), 0o600)
        return record

    def read(self, subject):
        try:
            record = json.loads(self.path(subject).read_text())
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    def clear(self, subject):
        self.path(subject).unlink(missing_ok=True)
