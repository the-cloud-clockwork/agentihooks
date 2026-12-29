"""The numbered sections of a plan: one section by its heading number, and the sections a text names."""

import re
from typing import Any, NamedTuple

from scripts.swarm_ledger import plan_ranges

ranges: Any = plan_ranges
HEADING = re.compile(r"§?([A-Z](?:\.\d+)+|\d+(?:\.\d+)*|[A-Z](?=[.):]))(?!\w|\.\w)")
LETTERED = re.compile(r"(?<![\w.])[A-Z](?:\.\d+)+(?!\w|\.\w)")
NUMBER = r"(?:[A-Z]|\d+)(?:\.\d+)*(?!\w|\.\w)"
SERIES = re.compile(rf"\b[Ss]ections?\s+{NUMBER}(?:(?:,\s*(?:and\s+|or\s+)?|\s+(?:and|or|to)\s+){NUMBER})*")


class Section(NamedTuple):
    number: str
    title: str
    first: int
    last: int


def numbered(source: str) -> list[Section]:
    headings: list[tuple[int, int, str]] = [entry for entry in ranges.sections(source) if entry[1]]
    end = len(source.splitlines())
    found: list[Section] = []
    for index, (line, depth, title) in enumerate(headings):
        if match := HEADING.match(title):
            stop = next((n - 1 for n, level, _ in headings[index + 1 :] if level <= depth), end)
            found.append(Section(match[1], title, line, stop))
    return found


def text(source: str, number: str) -> str:
    known = numbered(source)
    wanted = number.strip().lstrip("§").rstrip(".").casefold()
    found = [section for section in known if section.number.casefold() == wanted]
    if not found:
        raise ValueError(f"no section {number} in this plan; {_listing(known)}")
    if _whole(source, found):
        raise ValueError(f"section {number} is the whole plan; {_listing(known)}")
    return "\n".join(_body(source, section) for section in found)


def mentions(text: str) -> set[str]:
    series = [number for match in SERIES.finditer(text) for number in re.findall(rf"\b{NUMBER}", match[0])]
    marked = re.findall(rf"§\s*({NUMBER})", text)
    return {*LETTERED.findall(text), *series, *marked}


def names(source: str, text: str, lines: str = "") -> str:
    """The sections of the plan the text names, outside the lines already printed as the task's slice."""
    start, end = ranges.bounds(lines) if lines else (0, 0)
    named = mentions(text)
    rows = [s for s in numbered(source) if s.number in named and not start <= s.first <= end]
    if not rows:
        return ""
    lead = "Sections of this plan the task names, each printed with agentihooks plan read --section NUMBER:"
    return f"\n{lead}\n{_rows(rows)}\n"


def _rows(sections: list[Section]) -> str:
    return "\n".join(f"- {section.title}" for section in sections)


def _listing(known: list[Section]) -> str:
    return f"its sections:\n{_rows(known)}" if known else "it has no numbered sections"


def _slices(source: str, section: Section) -> int | None:
    rows = ranges.sections(source)
    return next((n for n, _, row in rows if section.first < n <= section.last and ranges.ANCHOR.fullmatch(row)), None)


def _whole(source: str, selected: list[Section]) -> bool:
    headings = {n for n, depth, _ in ranges.sections(source) if depth}
    covered = {
        line for section in selected for line in range(section.first, _slices(source, section) or section.last + 1)
    }
    return all(n in covered or n in headings or not row.strip() for n, row in enumerate(source.splitlines(), start=1))


def _body(source: str, section: Section) -> str:
    cut = _slices(source, section)
    rows = "\n".join(source.splitlines()[section.first - 1 : cut - 1 if cut else section.last]).rstrip()
    if cut is None:
        return f"{rows}\n"
    return f"{rows}\n\nThe section goes on with task slices from plan line {cut}; they are not printed here.\n"
