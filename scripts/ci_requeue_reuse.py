from pathlib import Path
from typing import Any

KINDS = ("durations", "flakes", "coverage")


def same_inputs(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    raise NotImplementedError


def plan_digests(folder: Path) -> dict[str, str]:
    raise NotImplementedError


def passed_legs(folder: Path) -> list[int]:
    raise NotImplementedError


def choose(evidence: Path, current: dict[str, Any], run: int) -> dict[str, Any]:
    raise NotImplementedError


def confirmed(selection: dict[str, Any], root: Path) -> dict[str, Any]:
    raise NotImplementedError


def adopt_leg(restored: Path, leg: int, root: Path) -> bool:
    raise NotImplementedError


def main(argv: list[str] | None = None) -> int:
    raise NotImplementedError


if __name__ == "__main__":
    raise SystemExit(main())
