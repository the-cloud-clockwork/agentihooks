from pathlib import Path

TARGETS = ("claude", "codex")
WIRED = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PreCompact")


def faults(root: Path, target: str, limit: int) -> list[str]:
    raise NotImplementedError


def gate(root: Path, target: str) -> list[str]:
    raise NotImplementedError


def check() -> bool:
    raise NotImplementedError


def main(argv: list[str] | None = None) -> int:
    raise NotImplementedError


if __name__ == "__main__":
    raise SystemExit(main())
