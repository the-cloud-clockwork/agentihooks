import json
from collections.abc import Mapping
from typing import NotRequired, Protocol, TypedDict
from urllib.parse import quote

from scripts.instruction_register import vectors
from scripts.instruction_register.model import Candidate, Instruction, Registration, Vector
from scripts.swarm.keyspace import ROOT


class HashClient(Protocol):
    def hgetall(self, name: str) -> Mapping[str | bytes, str | bytes]: ...

    def hget(self, name: str, key: str) -> str | bytes | None: ...

    def hset(self, name: str, key: str, value: str) -> object: ...

    def hdel(self, name: str, key: str) -> object: ...


class _Row(TypedDict):
    text: str
    vector: list[float]


class _CheckpointRow(TypedDict):
    text: str
    vector: list[float]
    superseded: NotRequired[list[list[str]]]
    completed: bool
    reason: str
    failed_stages: NotRequired[list[str]]


class RedisVectorStore:
    def __init__(self, client: HashClient) -> None:
        self.client = client

    def _key(self, namespace: str) -> str:
        return f"{ROOT}:instruction-register:{quote(namespace, safe='')}"

    def put(self, namespace: str, instruction: Instruction, vector: Vector) -> None:
        payload = json.dumps({"text": instruction.text, "vector": vector}, allow_nan=False)
        self.client.hset(self._key(namespace), instruction.ref, payload)

    def references(self, namespace: str) -> tuple[str, ...]:
        return tuple(
            ref.decode() if isinstance(ref, bytes) else ref for ref in self.client.hgetall(self._key(namespace))
        )

    def delete(self, namespace: str, ref: str) -> None:
        self.client.hdel(f"{self._key(namespace)}:registrations", ref)
        self.client.hdel(self._key(namespace), ref)

    def nearest(self, namespace: str, vector: Vector, k: int) -> tuple[Candidate, ...]:
        entries: list[tuple[Instruction, Vector]] = []
        for ref, raw in self.client.hgetall(self._key(namespace)).items():
            row: _Row = json.loads(raw)
            name = ref.decode() if isinstance(ref, bytes) else ref
            entries.append((Instruction(name, row["text"]), tuple(row["vector"])))
        return vectors.nearest(entries, vector, k)

    def registration(self, namespace: str, ref: str) -> Registration | None:
        raw = self.client.hget(f"{self._key(namespace)}:registrations", ref)
        if raw is None:
            return None
        row: _CheckpointRow = json.loads(raw)
        failed_stages = tuple(row.get("failed_stages", ()))
        superseded = row.get("superseded")
        if superseded is None:
            return Registration(
                Instruction(ref, row["text"]), tuple(row["vector"]), (), True, row["reason"], failed_stages
            )
        return Registration(
            Instruction(ref, row["text"]),
            tuple(row["vector"]),
            tuple(Instruction(judged, text) for judged, text in superseded),
            row["completed"],
            row["reason"],
            failed_stages,
        )

    def checkpoint(self, namespace: str, registration: Registration) -> None:
        payload = json.dumps(
            {
                "text": registration.instruction.text,
                "vector": registration.vector,
                "superseded": [[judged.ref, judged.text] for judged in registration.superseded],
                "completed": registration.completed,
                "reason": registration.reason,
                "failed_stages": registration.failed_stages,
            },
            allow_nan=False,
        )
        self.client.hset(f"{self._key(namespace)}:registrations", registration.instruction.ref, payload)
