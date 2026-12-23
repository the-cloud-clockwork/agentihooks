"""Memory storage in a JSONL file under the agentihooks home."""

import json
import os
import uuid
from dataclasses import asdict, dataclass
from time import time
from typing import List, Optional


@dataclass
class Memory:
    id: str
    content: str
    summary: str
    tags: List[str]
    session_id: str
    source: str  # "manual" | "auto" | "transcript"
    agent: str
    created_at: float

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Memory":
        data = dict(data)  # shallow copy
        if isinstance(data.get("tags"), str):
            data["tags"] = json.loads(data["tags"])
        if isinstance(data.get("created_at"), str):
            data["created_at"] = float(data["created_at"])
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})  # NOSONAR


from hooks.config import AGENTIHOOKS_HOME

_AGENT: str = os.getenv("AGENTICORE_AGENT", "unknown")


class MemoryStore:
    """Persistent memory store in one JSONL file."""

    def __init__(self) -> None:
        self._file_path = AGENTIHOOKS_HOME / "agent_memories.jsonl"

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def save(
        self,
        content: str,
        tags: Optional[List[str]] = None,
        summary: Optional[str] = None,
        session_id: Optional[str] = None,
        source: str = "manual",
    ) -> Memory:
        """Persist a new memory. Returns the created Memory."""
        tags = tags or []
        memory = Memory(
            id=str(uuid.uuid4()),
            content=content,
            summary=summary or content[:100],
            tags=tags,
            session_id=session_id or "manual",
            source=source,
            agent=_AGENT,
            created_at=time(),
        )

        self._file_save(memory)

        return memory

    def search(
        self,
        query: str,
        tags: Optional[List[str]] = None,
        limit: int = 10,
    ) -> List[Memory]:
        """Keyword search across content, summary, and tags."""
        return self._file_search(query, tags, limit)

    def recall(
        self,
        session_id: Optional[str] = None,
        tags: Optional[List[str]] = None,
        limit: int = 10,
        since_hours: Optional[int] = None,
    ) -> List[Memory]:
        """Recall recent memories, optionally filtered."""
        return self._file_recall(session_id, tags, limit, since_hours)

    def get(self, memory_id: str) -> Optional[Memory]:
        return self._file_get(memory_id)

    def delete(self, memory_id: str) -> bool:
        return self._file_delete(memory_id)

    def clear(self) -> int:
        """Delete all memories. Returns count deleted."""
        return self._file_clear()

    def list_all(self, limit: int = 20, offset: int = 0) -> List[Memory]:
        return self._file_list(limit, offset)

    # ------------------------------------------------------------------
    # File implementation
    # ------------------------------------------------------------------

    def _file_read_all(self) -> List[dict]:
        if not self._file_path.exists():
            return []
        entries = []
        with open(self._file_path, "r") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return entries

    def _file_write_all(self, entries: List[dict]) -> None:
        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._file_path, "w") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")

    def _file_save(self, mem: Memory) -> None:
        self._file_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._file_path, "a") as f:
            f.write(json.dumps(mem.to_dict()) + "\n")

    def _file_search(self, query: str, tags: Optional[List[str]], limit: int) -> List[Memory]:
        query_lower = query.lower()
        entries = self._file_read_all()
        results = []
        for entry in reversed(entries):  # newest first
            searchable = (
                f"{entry.get('content', '')} {entry.get('summary', '')} {json.dumps(entry.get('tags', []))}".lower()
            )
            if query_lower not in searchable:
                continue
            if tags and not set(tags).issubset(set(entry.get("tags", []))):
                continue
            results.append(Memory.from_dict(entry))
            if len(results) >= limit:
                break
        return results

    def _file_recall(self, session_id, tags, limit, since_hours) -> List[Memory]:
        entries = self._file_read_all()
        cutoff = time() - since_hours * 3600 if since_hours else 0
        results = []
        for entry in reversed(entries):
            created = float(entry.get("created_at", 0))
            if since_hours and created < cutoff:
                continue
            if session_id and entry.get("session_id") != session_id:
                continue
            if tags and not set(tags).issubset(set(entry.get("tags", []))):
                continue
            results.append(Memory.from_dict(entry))
            if len(results) >= limit:
                break
        return results

    def _file_get(self, memory_id: str) -> Optional[Memory]:
        for entry in self._file_read_all():
            if entry.get("id") == memory_id:
                return Memory.from_dict(entry)
        return None

    def _file_delete(self, memory_id: str) -> bool:
        entries = self._file_read_all()
        new_entries = [e for e in entries if e.get("id") != memory_id]
        if len(new_entries) == len(entries):
            return False
        self._file_write_all(new_entries)
        return True

    def _file_clear(self) -> int:
        entries = self._file_read_all()
        count = len(entries)
        if self._file_path.exists():
            self._file_path.write_text("")
        return count

    def _file_list(self, limit: int, offset: int) -> List[Memory]:
        entries = self._file_read_all()
        entries.sort(key=lambda e: float(e.get("created_at", 0)), reverse=True)
        sliced = entries[offset : offset + limit]
        return [Memory.from_dict(e) for e in sliced]
