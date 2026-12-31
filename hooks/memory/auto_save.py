"""Auto-save session digest as a memory on Stop.

Reads the transcript, extracts user prompts + assistant responses,
creates a condensed digest, and stores it via MemoryStore.
"""

from collections.abc import Iterable, Iterator
from pathlib import Path

from hooks.common import log
from hooks.memory.records import TranscriptRecord


def auto_save_session(session_id: str, transcript_path: str) -> None:
    path = Path(transcript_path)
    if not path.exists():
        return
    try:
        from hooks.memory.store import MemoryStore
        from hooks.memory.transcript_checkpoint import conversation_checkpoint

        with conversation_checkpoint(path, f"auto-save:{session_id}") as checkpoint:
            state = checkpoint.state
            for entry in _read_transcript(path, checkpoint.records()):
                text = entry["text"]
                if entry["type"] == "user":
                    state.setdefault("first_user", text.strip())
                    state["turns"] = state.get("turns", 0) + 1
                else:
                    state["last_assistant"] = text.strip()
                    state["turns"] = state.get("turns", 0) + 1
            if "first_user" not in state:
                return
            digest = _digest(
                state["first_user"], state.get("last_assistant", "(no response)"), state["turns"], session_id
            )
            MemoryStore().save(
                content=digest,
                tags=["auto", "session-summary"],
                summary=state["first_user"].split("\n")[0][:100],
                session_id=session_id,
                source="auto",
            )
        log("Memory auto-save completed", {"session_id": session_id})
    except Exception as e:
        log("Memory auto-save failed", {"session_id": session_id, "error": str(e)})


def _read_transcript(path: Path, records: Iterable[TranscriptRecord] | None = None) -> Iterator[dict[str, str]]:
    from hooks.memory.transcript_reader import iter_transcript_records

    for rec in iter_transcript_records(path) if records is None else records:
        kind = rec["kind"] if "kind" in rec else ""
        text = rec["text"] if "text" in rec else ""
        if kind == "user_text":
            yield {"type": "user", "text": text}
        elif kind in ("assistant_text", "turn_complete") and text:
            yield {"type": "assistant", "text": text}


def _digest(first_user: str, last_assistant: str, num_turns: int, session_id: str) -> str:
    parts = [
        f"[Task] {first_user}",
        f"[Result] {last_assistant}",
        f"[Stats] {num_turns} turns | session: {session_id}",
    ]
    digest = "\n\n".join(parts)
    max_len = 4000
    if len(digest) > max_len:
        task_section = parts[0][:1500]
        stats_section = parts[2]
        remaining = max_len - len(task_section) - len(stats_section) - 100
        result_section = f"[Result] {last_assistant[:remaining]}..."
        omitted = num_turns - 2
        digest = f"{task_section}\n\n[... {omitted} messages omitted ...]\n\n{result_section}\n\n{stats_section}"
    return digest
