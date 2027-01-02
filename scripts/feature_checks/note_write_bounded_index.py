from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from scripts.inbox.seats import SeatMemory, seat_address
from scripts.instruction_register import swarm
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryJudge, MemoryReranker, MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Floors, Instruction, Vector
from scripts.instruction_register.swarm_sources import note_namespace
from scripts.swarm import naming


class CountingEmbedder:
    def __init__(self) -> None:
        self.calls = 0

    def embed(self, text: str) -> Vector:
        self.calls += 1
        return (1.0, 0.0)


def holds() -> bool:
    slug = naming.proof_slug(  # pyright: ignore[reportUnknownMemberType]
        {"AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "123456", 1), "AGENTIHOOKS_SWARM_TASK": "noteindex"}
    )
    seat = seat_address(slug, naming.seat_label("eng", 1))
    namespace = note_namespace(seat)
    entries = tuple(Instruction(str(number), f"note {number}") for number in range(1, 102))
    source = MemorySource({namespace: entries})
    vectors = MemoryVectorStore()
    embedder = CountingEmbedder()
    engine = Register(embedder, MemoryReranker(), MemoryJudge(), vectors, source, floors=Floors())

    def seats(key: str) -> set[str]:
        return {seat}

    def learned(address: str) -> list[dict[str, str]]:
        return [{"text": entry.text} for entry in entries]

    def index(current: str) -> str:
        return "notes"

    client = SimpleNamespace(smembers=seats)
    memory = cast(
        SeatMemory,
        SimpleNamespace(
            redis=client,
            learned=learned,
            learned_index=index,
        ),
    )
    with (
        patch.object(swarm, "build", return_value=engine),
        patch.object(swarm, "fail_fast", return_value=embedder),
        patch.object(swarm, "RedisVectorStore", return_value=vectors),
    ):
        swarm.register_note(memory, seat, 101)
        bounded = embedder.calls <= 6 and "101" in vectors.references(namespace)
        failures = swarm.fill_notes(memory, slug)
    return bounded and not failures and len(vectors.references(namespace)) == 101


if __name__ == "__main__":
    raise SystemExit(0 if holds() else 1)
