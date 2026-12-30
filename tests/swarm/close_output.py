import re

NUMBER = r"[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?"
STEP = re.compile(rf"close: [^\n]+ \(limit {NUMBER}s; total limit {NUMBER}s\)")


def refusal_lines(stderr: str) -> str:
    lines = stderr.splitlines(keepends=True)
    while lines and lines[0].startswith("close: "):
        line = lines.pop(0)
        assert STEP.fullmatch(line.rstrip("\n")), line
    assert lines and lines[0].startswith("swarm: "), stderr
    return "".join(lines)
