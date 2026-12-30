"""Auto-save session digest as a memory on Stop.

Reads the transcript, extracts user prompts + assistant responses,
creates a condensed digest, and stores it via MemoryStore.
"""

from pathlib import Path
from typing import Optional

from hooks.common import log


def auto_save_session(session_id: str, transcript_path: str) -> None:
    path = Path(transcript_path)
    if not path.exists():
        return
    try:
        from hooks.memory.store import MemoryStore
        from hooks.memory.transcript_checkpoint import conversation_checkpoint

        with conversation_checkpoint(path, f"auto-save:{session_id}") as checkpoint:
            state = checkpoint.state
            for rec in checkpoint.records():
                kind, text = rec.get("kind"), rec.get("text", "")
                if kind == "user_text":
                    state.setdefault("first_user", text.strip())
                    state["turns"] = state.get("turns", 0) + 1
                elif kind in ("assistant_text", "turn_complete") and text:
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


def _read_transcript(path: Path) -> list[dict]:
    """Extract user/assistant text entries from a claude or codex transcript."""
    from hooks.memory.transcript_reader import iter_transcript_records

    entries = []
    for rec in iter_transcript_records(path):
        kind = rec.get("kind", "")
        if kind == "user_text":
            entries.append({"type": "user", "text": rec.get("text", "")})
        elif kind in ("assistant_text", "turn_complete") and rec.get("text"):
            entries.append({"type": "assistant", "text": rec.get("text", "")})
    return entries


def _build_summary(entries: list[dict]) -> str:
    """Build a one-line summary from the first user message."""
    for entry in entries:
        if entry["type"] == "user":
            text = entry["text"].strip()
            # Take first line, truncate to 100 chars
            first_line = text.split("\n")[0][:100]
            return first_line
    return "Session summary"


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


def _build_digest(entries: list[dict], session_id: str) -> Optional[str]:
    user_entries = [e for e in entries if e["type"] == "user"]
    assistant_entries = [e for e in entries if e["type"] == "assistant"]
    if not user_entries:
        return None
    return _digest(
        user_entries[0]["text"].strip(),
        assistant_entries[-1]["text"].strip() if assistant_entries else "(no response)",
        len(user_entries) + len(assistant_entries),
        session_id,
    )
