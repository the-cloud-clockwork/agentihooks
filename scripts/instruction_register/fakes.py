from collections.abc import Mapping, Sequence

from scripts.instruction_register import vectors
from scripts.instruction_register.model import Candidate, Instruction, Registration, Vector
from scripts.instruction_register.ports import Reranker


class MemoryEmbedder:
    def __init__(self, embeddings: Mapping[str, Vector]) -> None:
        self.embeddings = dict(embeddings)

    def embed(self, text: str) -> Vector:
        return self.embeddings[text]


class MemoryReranker(Reranker):
    def rerank(self, text: str, candidates: Sequence[Candidate], k: int) -> tuple[Candidate, ...]:
        return tuple(candidates[:k])


class MemoryJudge:
    def __init__(self, refs: Sequence[str] = ()) -> None:
        self.refs = tuple(refs)

    def judge(self, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        known = {candidate.instruction.ref for candidate in candidates}
        return tuple(ref for ref in self.refs if ref in known)


class EagerModels:
    """A reranker that scores every candidate as fully relevant and a judge that marks every candidate, keeping
    what the judge was shown."""

    def __init__(self) -> None:
        self.shown: list[tuple[Candidate, ...]] = []

    def rerank(self, text: str, candidates: Sequence[Candidate], k: int) -> tuple[Candidate, ...]:
        return tuple(Candidate(candidate.instruction, 1.0) for candidate in candidates[:k])

    def judge(self, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        self.shown.append(tuple(candidates))
        return tuple(candidate.instruction.ref for candidate in candidates)


class MemorySource:
    def __init__(self, entries: Mapping[str, Sequence[Instruction]]) -> None:
        self.instructions = {namespace: {item.ref: item for item in items} for namespace, items in entries.items()}

    def remove(self, namespace: str, instruction: Instruction) -> bool:
        entries = self.instructions.get(namespace, {})
        current = entries.get(instruction.ref)
        if current is not None and current != instruction:
            return False
        entries.pop(instruction.ref, None)
        return True

    def entries(self, namespace: str) -> tuple[Instruction, ...]:
        return tuple(self.instructions.get(namespace, {}).values())


class MemoryVectorStore:
    def __init__(self) -> None:
        self.vectors: dict[str, dict[str, tuple[Instruction, Vector]]] = {}
        self.registrations: dict[str, dict[str, Registration]] = {}

    def put(self, namespace: str, instruction: Instruction, vector: Vector) -> None:
        self.vectors.setdefault(namespace, {})[instruction.ref] = (instruction, vector)

    def references(self, namespace: str) -> tuple[str, ...]:
        return tuple(self.vectors.get(namespace, {}))

    def delete(self, namespace: str, ref: str) -> None:
        self.registrations.get(namespace, {}).pop(ref, None)
        self.vectors.get(namespace, {}).pop(ref, None)

    def nearest(self, namespace: str, vector: Vector, k: int) -> tuple[Candidate, ...]:
        return vectors.nearest(self.vectors.get(namespace, {}).values(), vector, k)

    def registration(self, namespace: str, ref: str) -> Registration | None:
        return self.registrations.get(namespace, {}).get(ref)

    def checkpoint(self, namespace: str, registration: Registration) -> None:
        self.registrations.setdefault(namespace, {})[registration.instruction.ref] = registration


def stored(namespace: str, held: Mapping[str, Vector]) -> tuple[MemorySource, MemoryVectorStore]:
    """A source and a vector store holding one instruction per ref, each with its vector and the text
    "text of REF"."""
    entries = [Instruction(ref, f"text of {ref}") for ref in held]
    store = MemoryVectorStore()
    for entry in entries:
        store.put(namespace, entry, held[entry.ref])
    return MemorySource({namespace: entries}), store
