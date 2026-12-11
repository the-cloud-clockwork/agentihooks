from collections.abc import Iterable
from math import hypot

from scripts.instruction_register.model import Candidate, Instruction, Vector

SIMILARITY_FLOOR = 0.7


def cosine(left: Vector, right: Vector) -> float:
    product = sum(a * b for a, b in zip(left, right, strict=True))
    norm = hypot(*left) * hypot(*right)
    return product / norm if norm else 0.0


def nearest(entries: Iterable[tuple[Instruction, Vector]], vector: Vector, k: int) -> tuple[Candidate, ...]:
    if k <= 0:
        return ()
    candidates = [Candidate(instruction, cosine(vector, stored)) for instruction, stored in entries]
    candidates.sort(key=lambda candidate: (-candidate.score, candidate.instruction.ref))
    return tuple(candidates[:k])
