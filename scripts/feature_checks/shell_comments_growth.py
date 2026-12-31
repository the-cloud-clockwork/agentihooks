"""Live check that setting shell comments apart takes time that grows with the length of the command, not its square."""

import time

SHORT = 4000
LONGER = 4
LIMIT = 8
LONG_COMMANDS = {
    "line breaks before a word": ("", "\\\n", "a #"),
    "line breaks glued to a word": ("a", "\\\n", "a #"),
    "line breaks before a comment": ("", "\\\n", "# a"),
    "comments": ("", "# a\n", ""),
    "hash signs glued to a word": ("a", "#", ""),
    "single quotes": ("'", "''", "#"),
    "an open double quote": ('"', '\\"', "#"),
    "an open quote with a dollar sign": ("$'", "\\'", "#"),
    "mixed quotes": ("#", "\n\"'\\'", ""),
    "dollar signs": ("", "$", "'#"),
}


def _taken(command: str) -> int:
    from scripts import shell_text

    took: list[int] = []
    for _ in range(3):
        started = time.thread_time_ns()
        shell_text.comments_apart(command)
        took.append(time.thread_time_ns() - started)
    return min(took)


def growth(shape: str) -> float:
    """How many times longer the reading takes once the repeated part is four times as long."""
    before, repeated, after = LONG_COMMANDS[shape]
    short, long = (before + repeated * size + after for size in (SHORT, SHORT * LONGER))
    return _taken(long) / max(_taken(short), 1)


def read_once() -> bool:
    """Whether every long command is read in time that follows its length."""
    return all(growth(shape) < LIMIT for shape in LONG_COMMANDS)
