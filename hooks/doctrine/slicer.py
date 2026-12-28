import re
from dataclasses import dataclass

from hooks.config import _manifesto_front

NUMBERED = re.compile(r"^(?:##|###) (\d+(?:\.\d+)*)\.?[ \t]+(.+?)\s*$")
FENCE = re.compile(r"(```|~~~)")


@dataclass(frozen=True)
class Section:
    number: str
    title: str
    text: str


def sections(text: str) -> list[Section]:
    body = _manifesto_front(text)[1]
    cuts: list[tuple[int, re.Match[str]]] = []
    offset, fenced = 0, False
    for line in body.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and (match := NUMBERED.match(line)):
            cuts.append((offset, match))
        offset += len(line)
    ends = [*(offset for offset, _ in cuts[1:]), len(body)]
    return [Section(match.group(1), match.group(2), body[start:end]) for (start, match), end in zip(cuts, ends)]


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
