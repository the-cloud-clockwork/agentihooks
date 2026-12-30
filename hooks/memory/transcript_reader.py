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
from typing import Iterator, TextIO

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


def _array_entries(handle: TextIO) -> Iterator[object]:
    decoder = json.JSONDecoder()
    buffer = ""
    expected = "["
    eof = False
    while True:
        buffer = buffer.lstrip()
        if expected:
            if not buffer and not eof:
                buffer += handle.read(65536)
                eof = not buffer
                continue
            if buffer.startswith("]") and expected == ",":
                return
            if not buffer.startswith(expected):
                return
            buffer = buffer[1:].lstrip()
            expected = ""
        if buffer.startswith("]"):
            return
        try:
            entry, end = decoder.raw_decode(buffer)
        except ValueError:
            if eof:
                return
            chunk = handle.read(65536)
            eof = not chunk
            buffer += chunk
            continue
        yield entry
        buffer = buffer[end:]
        expected = ","


def _load_entries(path: Path) -> Iterator[object]:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            while char := handle.read(1):
                if not char.isspace():
                    break
            handle.seek(0)
            if char == "[":
                yield from _array_entries(handle)
                return
            for line in handle:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def iter_transcript_entries(path: Path) -> Iterator[object]:
    yield from _load_entries(path)


def iter_transcript_records(path: str | Path) -> Iterator[TranscriptRecord]:
    p = Path(path)
    if p.exists():
        yield from normalize_entries(detect_transcript_format(p), _load_entries(p))
