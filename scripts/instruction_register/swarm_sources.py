from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from scripts.instruction_register.model import Instruction

if TYPE_CHECKING:
    from scripts.inbox.seats import SeatMemory, SwarmCulture


def culture_entries(text: str) -> tuple[Instruction, ...]:
    return tuple(
        Instruction(hashlib.sha256(line.encode()).hexdigest(), line)
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def note_namespace(address: str) -> str:
    return f"swarm:{address.rpartition('@')[2]}:seat:{address}"


@dataclass(frozen=True)
class NoteSource:
    memory: SeatMemory
    address: str
    number: int = 0

    @property
    def namespace(self) -> str:
        return note_namespace(self.address)

    def entries(self, namespace: str) -> tuple[Instruction, ...]:
        return tuple(
            Instruction(str(number), note["text"])
            for number, note in enumerate(self.memory.learned(self.address), 1)
            if "retired" not in note
        )

    def remove(self, namespace: str, instruction: Instruction) -> bool:
        from scripts.inbox.seats import LEARNED_WRITE_ATTEMPTS, SeatError
        from scripts.swarm.store_faults import Changed

        number = int(instruction.ref)
        if not 0 < number < self.number:
            return False
        key = self.memory.key(self.address, "learned")
        for _ in range(LEARNED_WRITE_ATTEMPTS):
            with self.memory.redis.pipeline() as pipe:
                try:
                    pipe.watch(key)
                    raw = pipe.lindex(key, number - 1)
                    if raw is None:
                        return True
                    note: dict[str, Any] = json.loads(raw)
                    if "retired" in note:
                        return True
                    current = pipe.lindex(key, self.number - 1)
                    if current is None or note["text"] != instruction.text:
                        return False
                    incoming: dict[str, Any] = json.loads(current)
                    if "retired" in incoming or (
                        note.get("maturity") == "canon" and incoming.get("maturity") != "canon"
                    ):
                        return False
                    retired = {
                        "by": incoming["occupant"],
                        "reason": f"superseded by learned note {self.number}",
                        "at": incoming["at"],
                        "successor": self.number,
                    }
                    pipe.multi()
                    pipe.lset(key, number - 1, json.dumps({**note, "retired": retired}))
                    pipe.execute()
                    return True
                except Changed:
                    continue
        raise SeatError(f"seat {self.address} kept changing; supersession could not be written")


@dataclass(frozen=True)
class CultureSource:
    culture: SwarmCulture
    slug: str
    incoming: Instruction | None = None

    @property
    def namespace(self) -> str:
        return f"swarm:{self.slug}:culture"

    def entries(self, namespace: str) -> tuple[Instruction, ...]:
        return culture_entries(self.culture.get(self.slug))

    def remove(self, namespace: str, instruction: Instruction) -> bool:
        from scripts.inbox.seats import LEARNED_WRITE_ATTEMPTS, SeatError
        from scripts.swarm.store_faults import Changed

        key = self.culture.key(self.slug)
        for _ in range(LEARNED_WRITE_ATTEMPTS):
            with self.culture.redis.pipeline() as pipe:
                try:
                    pipe.watch(key)
                    text = pipe.get(key) or ""
                    entries = culture_entries(text)
                    if instruction not in entries:
                        return True
                    if self.incoming not in entries:
                        return False
                    target = max(index for index, entry in enumerate(entries) if entry == instruction)
                    incoming = max(index for index, entry in enumerate(entries) if entry == self.incoming)
                    if target >= incoming:
                        return False
                    kept = "".join(
                        line for line in text.splitlines(keepends=True) if line.splitlines()[0] != instruction.text
                    )
                    pipe.multi()
                    pipe.set(key, kept)
                    pipe.execute()
                    return True
                except Changed:
                    continue
        raise SeatError(f"swarm {self.slug} culture kept changing; supersession could not be written")
