import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from hooks import config
from hooks.doctrine.schema import DoctrineError, KernelEntry

NUMBERED = re.compile(r"^(?:##|###) (\d+(?:\.\d+)*)\.?[ \t]+(.+)")
HEADING = re.compile(r"(#{1,6})[ \t]+(\S.*)")
NUMBER = re.compile(r"^\d+(?:\.\d+)*\.?[ \t]+")
FENCE = re.compile(r"(```|~~~)")


@dataclass(frozen=True)
class Section:
    number: str
    title: str
    text: str


def sections(text: str) -> list[Section]:
    body = config.manifesto_body(text=text)
    cuts: list[tuple[int, re.Match[str]]] = []
    offset, fenced = 0, False
    for line in body.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and (match := NUMBERED.match(line)):
            cuts.append((offset, match))
        offset += len(line)
    ends = [*(offset for offset, _ in cuts[1:]), len(body)]
    return [Section(match.group(1), match.group(2).strip(), body[start:end]) for (start, match), end in zip(cuts, ends)]


def slice(text: str, number: str, depth: int | None = None) -> str:
    if depth is not None and depth < 0:
        raise ValueError("section depth must be nonnegative")
    parts = sections(text)
    start = next((index for index, part in enumerate(parts) if part.number == number), None)
    if start is None:
        raise KeyError(number)
    selected = [parts[start].text]
    for part in parts[start + 1 :]:
        if not part.number.startswith(number + "."):
            break
        if depth is None or part.number.count(".") - number.count(".") <= depth:
            selected.append(part.text)
    return "".join(selected)


def passage(text: str, heading: str = "") -> str:
    """The part under one heading, its deeper headings included, word for word; the whole body without a heading."""
    body = config.manifesto_body(text=text)
    if not heading:
        return body.strip()
    kept: list[str] = []
    level, fenced = 0, False
    for line in body.splitlines(keepends=True):
        found = None if fenced else HEADING.match(line.rstrip())
        if FENCE.match(line):
            fenced = not fenced
        if found and level and len(found[1]) <= level:
            break
        if found and not level and heading in (found[2], NUMBER.sub("", found[2])):
            level = len(found[1])
        if level:
            kept.append(line)
    if not kept:
        raise KeyError(heading)
    return "".join(kept).strip()


def whole_paths(entries: Iterable[KernelEntry]) -> set[Path]:
    return {
        entry.path.resolve() for entry in entries if entry.path is not None and not entry.heading and not entry.text
    }


def kernel_text(entry: KernelEntry) -> str:
    """What a kernel entry puts into the start text: its own words, else the part of its file it names."""
    if entry.text or entry.path is None:
        return entry.text
    if entry.path.parent.name == "manifestos":
        raise DoctrineError(f"kernel entry {entry.id} names the manifesto {entry.path.name}, which stays on demand")
    try:
        text = entry.path.read_text()
        return text if entry.path.name == "CLAUDE.md" and not entry.heading else passage(text, entry.heading)
    except KeyError as exc:
        raise DoctrineError(f"kernel entry {entry.id} names no heading of {entry.path.name}: {entry.heading}") from exc
