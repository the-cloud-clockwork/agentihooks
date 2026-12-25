"""The unified transcript-record API.

``iter_transcript_records`` is the ONE parser for the ``transcript_path`` a hook
payload points at, covering both host formats:

   - Claude Code transcripts: entries ``{type: user|assistant, message:
     {content: [{type: text|tool_use|tool_result, ...}]}}`` (JSONL or a bare
     JSON array).
   - Codex rollouts (verified against codex-cli 0.147.0): lines ``{type,
     payload}`` where ``response_item`` payloads carry ``{type: message, role,
     content: [{type: input_text|output_text, text}]}`` /
     ``function_call`` / ``function_call_output``, and ``event_msg`` payloads
     carry ``token_count`` / ``task_complete`` (with ``last_agent_message``).

   The brain marker scan, memory auto-save and Stop metrics iterate these records.
"""

import json
from pathlib import Path
from typing import Iterator

from hooks.memory.records import CODEX_TYPES, TranscriptRecord, is_copilot_type, normalize_entries


def detect_transcript_format(path: str | Path) -> str:
    """Return ``"codex"``, ``"copilot"`` or ``"claude"`` by peeking at the first records.

    A single corrupt line (e.g. a rollout read mid-write) must not misdetect
    the whole file as claude — scan up to the first 5 lines that actually
    parse as JSON before giving up.
    """
    p = Path(path)
    try:
        with open(p, errors="replace") as f:
            checked = 0
            for line in f:
                line = line.strip()
                if not line:
                    continue
                if line.startswith("["):
                    return "claude"  # bare-array variant is claude-only
                try:
                    first = json.loads(line)
                except json.JSONDecodeError:
                    continue
                checked += 1
                if first.get("type") in CODEX_TYPES:
                    return "codex"
                if is_copilot_type(first.get("type")):
                    return "copilot"
                if checked >= 5:
                    break
    except OSError:
        pass
    return "claude"


def _load_entries(path: Path) -> list[dict]:
    """Tolerant load: JSONL (skipping bad lines) or a bare JSON array."""
    try:
        content = path.read_text(errors="replace").strip()
    except OSError:
        return []
    if not content:
        return []
    if content.startswith("["):
        try:
            loaded = json.loads(content)
            return loaded if isinstance(loaded, list) else []
        except json.JSONDecodeError:
            return []
    entries = []
    for line in content.split("\n"):
        line = line.strip()
        if line:
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def iter_transcript_records(path: str | Path) -> Iterator[TranscriptRecord]:
    """Yield unified records from a Claude, Codex or Copilot transcript."""
    p = Path(path)
    if not p.exists():
        return
    entries = _load_entries(p)
    if not entries:
        return
    yield from normalize_entries(detect_transcript_format(p), entries)
