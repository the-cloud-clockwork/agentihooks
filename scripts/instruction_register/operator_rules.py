"""The bundle's operator rule register rendered as a docs page and checked against the live swarm culture."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

REGISTER = Path("operator-rules.json")
RECORDS = Path("profiles/master/operator-rule-sources.md")
PAGE = Path("docs/reference/operator-rules.md")
RULES_HEADING = "## Rules\n"


class RegisterError(ValueError):
    """The bundle holds no readable operator rule register or culture and canon record."""


@dataclass(frozen=True)
class Rule:
    """One register rule as the docs page shows it."""

    id: str
    words: str
    date: str | None
    source: str


@dataclass(frozen=True)
class Report:
    """The culture and canon sourced rules checked, the ids still held and the rules no longer held with their kind."""

    checked: int
    present: tuple[str, ...]
    missing: tuple[tuple[Rule, str], ...]


def load(bundle: Path) -> tuple[Rule, ...]:
    """Every rule of the register in ``bundle``, in register order."""
    raise NotImplementedError


def page(rules: tuple[Rule, ...]) -> str:
    """The docs page text for ``rules``."""
    raise NotImplementedError


def parse(text: str) -> tuple[Rule, ...]:
    """The rules a docs page shows, read back from its text."""
    raise NotImplementedError


def recorded(bundle: Path) -> tuple[tuple[Rule, str], ...]:
    """The register rules recorded from seat canon or swarm culture, each with its kind."""
    raise NotImplementedError


def missing(scoped: tuple[tuple[Rule, str], ...], culture: str, canon: tuple[str, ...]) -> Report:
    """Which ``scoped`` rules neither ``culture`` nor any ``canon`` note holds."""
    raise NotImplementedError


def as_json(report: Report) -> dict[str, Any]:
    """The report as the culture check prints it."""
    raise NotImplementedError


def linked_bundle() -> Path | None:
    """The bundle checkout this install links, or nothing."""
    raise NotImplementedError


def main(argv: list[str] | None = None) -> int:
    """Render the docs page from the bundle register, or check the committed page against it."""
    raise NotImplementedError


if __name__ == "__main__":
    raise SystemExit(main())
