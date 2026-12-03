from dataclasses import dataclass

type Vector = tuple[float, ...]


@dataclass(frozen=True)
class Instruction:
    ref: str
    text: str


@dataclass(frozen=True)
class Candidate:
    instruction: Instruction
    score: float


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
