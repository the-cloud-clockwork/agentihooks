from pathlib import Path


def repeated(value: Path, roots: tuple[Path, ...]) -> bool:
    # ruleid: feature-test-isolation-resolves-once
    return any(value.resolve().is_relative_to(root) for root in roots)


def resolved_once(value: Path, roots: tuple[Path, ...]) -> bool:
    resolved = value.resolve()
    # ok: feature-test-isolation-resolves-once
    return any(resolved.is_relative_to(root) for root in roots)
