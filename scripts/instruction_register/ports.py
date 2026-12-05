from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from scripts.instruction_register.model import Candidate, Instruction, Registration, Vector


class EmbeddingRefusal(ValueError):
    pass


@runtime_checkable
class Embedder(Protocol):
    def embed(self, text: str) -> Vector: ...


@runtime_checkable
class Reranker(Protocol):
    def rerank(self, text: str, candidates: Sequence[Candidate], k: int) -> Sequence[Candidate]: ...


@runtime_checkable
class Judge(Protocol):
    def judge(self, text: str, candidates: Sequence[Candidate]) -> Sequence[str]: ...


@runtime_checkable
class VectorStore(Protocol):
    def nearest(self, namespace: str, vector: Vector, k: int) -> Sequence[Candidate]: ...

    def put(self, namespace: str, instruction: Instruction, vector: Vector) -> None: ...

    def references(self, namespace: str) -> Sequence[str]: ...

    def delete(self, namespace: str, ref: str) -> None:
        """Drop the ref's checkpoint and then its vector, so no completed checkpoint outlives its vector."""
        ...

    def registration(self, namespace: str, ref: str) -> Registration | None: ...

    def checkpoint(self, namespace: str, registration: Registration) -> None: ...


@runtime_checkable
class Source(Protocol):
    def remove(self, namespace: str, instruction: Instruction) -> bool:
        """Remove the entry while its text equals the judged text and return True.

        An already absent ref succeeds for retries; an entry whose text changed stays and returns False.
        """
        ...

    def entries(self, namespace: str) -> Sequence[Instruction]: ...
