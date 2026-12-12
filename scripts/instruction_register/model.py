from dataclasses import dataclass

type Vector = tuple[float, ...]

RELEVANCE_FLOOR = 0.5
SIMILARITY_FLOOR = 0.7


@dataclass(frozen=True)
class Instruction:
    ref: str
    text: str


@dataclass(frozen=True)
class Candidate:
    instruction: Instruction
    score: float


@dataclass(frozen=True)
class Floors:
    """The lowest reranker relevance a candidate needs to reach the judge, and the lowest cosine to the new
    instruction a stored one needs to reach the reranker."""

    relevance: float = RELEVANCE_FLOOR
    similarity: float = SIMILARITY_FLOOR


@dataclass(frozen=True)
class Outcome:
    instruction: Instruction
    removed: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()
    stored: bool = False
    reason: str = ""
    kept: tuple[Instruction, ...] = ()
    failed_stages: tuple[str, ...] = ()


@dataclass(frozen=True)
class Registration:
    instruction: Instruction
    vector: Vector
    superseded: tuple[Instruction, ...]
    completed: bool = False
    reason: str = ""
    failed_stages: tuple[str, ...] = ()
