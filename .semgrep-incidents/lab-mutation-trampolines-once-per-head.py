from pathlib import Path

from scripts.ci_lab import run_mutation
from scripts.ci_lab.run_mutation import trampoline


def _trampolined(tree: Path, base: str, head: str) -> list[str]:
    return []


def mutation(pod: object, tree: Path, base: str, head: str) -> list[str]:
    # ruleid: lab-mutation-trampolines-once-per-head
    names = _trampolined(tree, base, head)
    # ruleid: lab-mutation-trampolines-once-per-head
    names += run_mutation.trampoline(tree, base, {1})
    # ruleid: lab-mutation-trampolines-once-per-head
    return names + [name for name in trampoline(tree, base, {1})]


def stored_trampolines(tree: Path, base: str, head: str) -> list[str]:
    # ok: lab-mutation-trampolines-once-per-head
    return _trampolined(tree, base, head)
