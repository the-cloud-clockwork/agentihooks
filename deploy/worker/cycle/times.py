"""The time of every step of one hive cycle, from the stamped lines of its two commands."""

import calendar
import re
import sys
import time
from pathlib import Path

STAMP = "%Y-%m-%dT%H:%M:%SZ"
LINE = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) (.+)")
STEP = re.compile(r"hive (create|remove) (hive-[a-z0-9]{4}): ([a-z ]+): .*")


def stamped(path: Path) -> list[tuple[int, str]]:
    """Every stamped line of a file as its second and its text."""
    found = [LINE.fullmatch(line) for line in path.read_text().splitlines()]
    return [(calendar.timegm(time.strptime(one[1], STAMP)), one[2]) for one in found if one]


def table(marks: list[tuple[int, str]], lines: list[tuple[int, str]]) -> list[str]:
    """One row for each step: when it ended and the seconds since the step before it, refusing more than one hive."""
    starts = {text.split()[3]: at for at, text in marks if text.startswith("command: ")}
    ends: dict[tuple[str, str], int] = {}
    hives: set[str] = set()
    for at, text in lines:
        if step := STEP.fullmatch(text):
            hives.add(step[2])
            ends[step[1], step[3]] = at
    if len(hives) != 1:
        raise ValueError(f"one cycle names one hive, not {sorted(hives)}")
    rows, before = [f"hive {hives.pop()}", "command | step | ended | seconds"], dict(starts)
    for (command, step), at in ends.items():
        rows.append(f"{command} | {step} | {time.strftime(STAMP, time.gmtime(at))} | {at - before[command]}")
        before[command] = at
    rows += [f"hive {command} took {before[command] - starts[command]} seconds" for command in ("create", "remove")]
    return [*rows, f"from the create command to the hive gone: {max(at for at, _ in marks) - starts['create']} seconds"]


def main(argv: list[str]) -> int:
    """Print the marks and the table."""
    marks, *files = (stamped(Path(path)) for path in argv)
    print("\n".join(f"{time.strftime(STAMP, time.gmtime(at))} {text}" for at, text in marks))
    print("\n".join(table(marks, [line for lines in files for line in lines])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
