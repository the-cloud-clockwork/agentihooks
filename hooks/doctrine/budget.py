from dataclasses import dataclass

from hooks.context.injection_budget import units

KERNEL = 12_000
ROLE = 4_000
TRIGGER = 2_000
DIGEST = 400
SECTION_SOFT = 8_000
SKILL_DESCRIPTION = 1_024
INSTRUCTIONS = 2_000
INSTRUCTIONS_HEAD = 512

LIMITS = {
    "kernel": KERNEL,
    "role": ROLE,
    "trigger": TRIGGER,
    "digest": DIGEST,
    "section_soft": SECTION_SOFT,
    "section": SECTION_SOFT,
    "skill_description": SKILL_DESCRIPTION,
    "instructions": INSTRUCTIONS,
    "instructions_head": INSTRUCTIONS_HEAD,
}


@dataclass(frozen=True)
class Violation:
    kind: str
    actual: int
    limit: int


def measure(kind: str, text: str) -> Violation | None:
    limit = LIMITS[kind]
    actual = units(text)
    return Violation(kind, actual, limit) if actual > limit else None
