"""The bundle's operator rule register rendered as a docs page and checked against the live swarm culture.

``render`` writes ``docs/reference/operator-rules.md`` from the register of the bundle named by ``--bundle``, or the
linked bundle, and ``check`` (the default) fails when the committed page differs from it. ``missing`` names each rule
the register recorded from seat canon or swarm culture that a culture text and the canon notes no longer hold;
``agentihooks swarm <slug> culture check`` prints that report for a live swarm. ``lapsed`` names the rules past their
end (scripts.ttl); a rendered home drops their words.
"""

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts import ttl
from scripts.docs_sanity import LAB_NAME

LAB = "<lab>"
REGISTER = Path("operator-rules.json")
RECORDS = Path("profiles/master/operator-rule-sources.md")
PAGE = Path("docs/reference/operator-rules.md")
RULES_HEADING = "## Rules\n"
HEADER = f"""---
title: Operator rules
parent: Reference
nav_order: 99
---

# Operator rules

Every rule of the operator rule register, `{REGISTER}` in the agentihooks bundle, in register order: its id, the date
the operator gave it when the register knows it, the bundle file it was taken from and every place it must appear. The
rule's words stay in the bundle, which is private; read them there by id. A path naming the home lab shows `{LAB}` in
its place. The bundle's own tests check each rule in each of its places. `python -m scripts.instruction_register.operator_rules render` writes this page from the register;
`check` fails when the page no longer matches it, and `tests/test_docs_operator_rules.py` fails when the page is edited
by hand.

Rules the register took from swarm culture or seat canon are checked against a live swarm with `agentihooks swarm
<slug> culture check`, which names each such rule that the culture and the canon notes of the master seats no longer hold.

{RULES_HEADING}"""
KINDS = {"Seat canon": "canon", "Swarm culture": "culture"}
SECTION = re.compile(r"^## (Seat canon|Swarm culture) [^\n]*\n(.*?)(?=(?<=\n)## |\Z)", re.MULTILINE | re.DOTALL)
META = re.compile(r"Date: ([^.]+)\. Source: `([^`]+)`\. Places: ((?:`[^`]+`(?:, `[^`]+`)*)?)\.")
QUOTED = re.compile(r"`([^`]+)`")
UNKNOWN = "unknown"
PACKAGE = "package:"


class RegisterError(ValueError):
    """The bundle holds no readable operator rule register or culture and canon record."""


@dataclass(frozen=True)
class Rule:
    """One register rule; the docs page shows all but its words."""

    id: str
    words: str
    date: str | None
    source: str
    places: tuple[str, ...]
    end: int = field(default=0, compare=False)


@dataclass(frozen=True)
class Lapsed:
    """The ended rules of a register: their ids, the words agents no longer receive and the words live rules keep."""

    ids: tuple[str, ...] = ()
    words: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()

    def drop(self, text: str) -> str:
        """The text without the words of the ended rules; words inside those of a live rule stay."""
        for words in self.words:
            held = [match.span() for kept in self.kept for match in _spaced(kept).finditer(text)]

            def cut(match: re.Match[str], held: list[tuple[int, int]] = held) -> str:
                start, stop = match.span()
                return match.group() if any(low <= start and stop <= high for low, high in held) else ""

            text = _spaced(words).sub(cut, text)
        return text


@dataclass(frozen=True)
class Report:
    """The culture and canon sourced rules checked, the ids still held and the rules no longer held with their kind."""

    checked: int
    present: tuple[str, ...]
    missing: tuple[tuple[Rule, str], ...]


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except FileNotFoundError as error:
        raise RegisterError(f"{path} is missing from the bundle") from error


def load(bundle: Path) -> tuple[Rule, ...]:
    """Every rule of the register in ``bundle``, in register order; a malformed register is a ``RegisterError``."""
    path = bundle / REGISTER
    text = _read(path)
    try:
        data: dict[str, Any] = json.loads(text)
        return tuple(
            Rule(
                rule["id"],
                rule["words"],
                rule.get("date"),
                rule["source"]["path"],
                tuple(place["path"] for place in rule.get("places", ())),
                ttl.standing_end(rule),
            )
            for rule in data["rules"]
        )
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise RegisterError(f"{path} is malformed: {error!r}") from error


def _public(path: str) -> str:
    return LAB_NAME.sub(LAB, path)


def _block(rule: Rule) -> str:
    places = ", ".join(f"`{_public(place)}`" for place in rule.places)
    return f"\n### {rule.id}\n\nDate: {rule.date or UNKNOWN}. Source: `{_public(rule.source)}`. Places: {places}.\n"


def page(rules: tuple[Rule, ...]) -> str:
    """The docs page text for ``rules``."""
    return HEADER + "".join(_block(rule) for rule in rules)


def _rule(block: str) -> Rule:
    lines = block.split("\n")
    if len(lines) < 3 or not (found := META.fullmatch(lines[2])):
        raise RegisterError(f"{PAGE}: rule {lines[0]} has no date, source and places line")
    date = None if found.group(1) == UNKNOWN else found.group(1)
    return Rule(lines[0], "", date, found.group(2), tuple(QUOTED.findall(found.group(3))))


def parse(text: str) -> tuple[Rule, ...]:
    """The rules a docs page shows, read back from its text."""
    _, _, body = text.partition(RULES_HEADING)
    return tuple(_rule(block) for block in body.split("\n### ")[1:])


def _flat(text: str) -> str:
    return " ".join(text.split()).casefold()


def _spaced(words: str) -> re.Pattern[str]:
    """The words as a pattern that takes any run of whitespace between them and never starts or ends inside a word."""
    return re.compile(rf"(?<!\w){r'\s+'.join(map(re.escape, words.split())) or '(?!)'}(?!\w)")


def _now_ms() -> int:
    """The wall clock in epoch milliseconds."""
    return int(time.time() * 1000)


def lapsed(bundle: Path | None) -> Lapsed:
    """The ended rules of the bundle's register, none when there is no readable register. The words of a rule taken
    from a package manifesto are package doctrine, so an ended one drops nothing."""
    try:
        rules = load(bundle) if bundle is not None else ()
    except (RegisterError, OSError):
        return Lapsed()
    now = _now_ms()
    ended = [rule for rule in rules if rule.end <= now]
    words = tuple(rule.words for rule in ended if not rule.source.startswith(PACKAGE))
    return Lapsed(tuple(rule.id for rule in ended), words, tuple(rule.words for rule in rules if rule.end > now))


def recorded(bundle: Path) -> tuple[tuple[Rule, str], ...]:
    """The live register rules recorded from seat canon or swarm culture, each with its kind."""
    now = _now_ms()
    rules = [rule for rule in load(bundle) if rule.end > now]
    kinds = {_flat(match.group(2)): KINDS[match.group(1)] for match in SECTION.finditer(_read(bundle / RECORDS))}
    return tuple(
        (rule, kinds[_flat(rule.words)])
        for rule in rules
        if rule.source == RECORDS.as_posix() and _flat(rule.words) and _flat(rule.words) in kinds
    )


def missing(scoped: tuple[tuple[Rule, str], ...], culture: str, canon: tuple[str, ...]) -> Report:
    """Which ``scoped`` rules neither ``culture`` nor any ``canon`` note holds."""
    held = (_flat(culture), *(_flat(note) for note in canon))
    present: list[str] = []
    absent: list[tuple[Rule, str]] = []
    for rule, kind in scoped:
        words = _flat(rule.words)
        if any(words in text for text in held):
            present.append(rule.id)
        else:
            absent.append((rule, kind))
    return Report(len(scoped), tuple(present), tuple(absent))


def as_json(report: Report) -> dict[str, Any]:
    """The report as the culture check prints it."""
    return {
        "checked": report.checked,
        "present": list(report.present),
        "missing": [{"id": rule.id, "kind": kind, "words": rule.words} for rule, kind in report.missing],
    }


def linked_bundle() -> Path | None:
    """The bundle checkout this install links, or nothing."""
    from hooks.context.profile_chain import bundle_path, read_state  # pyright: ignore[reportUnknownVariableType]

    return bundle_path(read_state(), os.environ)


def main(argv: list[str] | None = None) -> int:
    """Render the docs page from the bundle register, or check the committed page against it."""
    parser = argparse.ArgumentParser(prog="python -m scripts.instruction_register.operator_rules")
    parser.add_argument("action", nargs="?", choices=("check", "render"), default="check")
    parser.add_argument("--bundle", type=Path, default=None)
    parser.add_argument("--root", type=Path, default=Path())
    args = parser.parse_args(argv)
    bundle: Path | None = args.bundle or linked_bundle()
    if bundle is None:
        print("operator rules: no linked bundle; pass --bundle", file=sys.stderr)
        return 1
    try:
        expected = page(load(bundle))
    except RegisterError as error:
        print(f"operator rules: {error}", file=sys.stderr)
        return 1
    path: Path = args.root / PAGE
    if args.action == "render":
        path.write_text(expected)
        print(path)
        return 0
    if path.is_file() and path.read_text() == expected:
        return 0
    print(f"operator rules: {path} differs from {bundle / REGISTER}; run the render action", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
