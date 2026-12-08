from pathlib import Path

from scripts.ci_lab import run_mutation
from scripts.ci_lab.run_mutation import trampoline


def _trampolined(tree: Path, base: str, head: str) -> list[str]:
    return []


def mutation(pod: object, tree: Path, base: str, head: str) -> list[str]:
    # ruleid: lab-mutation-trampolines-once-per-head
    return _trampolined(tree, base, head)


class ByModule:
    def mutation(self, tree: Path, path: str) -> list[str]:
        # ruleid: lab-mutation-trampolines-once-per-head
        return run_mutation.trampoline(tree, path, {1})


class ByName:
    def mutation(self, tree: Path, path: str) -> list[str]:
        # ruleid: lab-mutation-trampolines-once-per-head
        return [name for name in trampoline(tree, path, {1})]


class Store:
    def put(self, tree: Path, base: str, head: str) -> list[str]:
        # ok: lab-mutation-trampolines-once-per-head
        return _trampolined(tree, base, head)
