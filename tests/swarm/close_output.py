import re

NUMBER = r"[0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?"
STEP = re.compile(rf"close: [^\n]+ \(limit {NUMBER}s; total limit {NUMBER}s\)")


def refusal_lines(stderr: str) -> str:
    lines = stderr.splitlines(keepends=True)
    assert lines and lines[-1].startswith("swarm: "), stderr
    answers = []
    for line in lines:
        if line.startswith("close: "):
            assert STEP.fullmatch(line.rstrip("\n")), line
        else:
            assert line.startswith("swarm: "), line
            answers.append(line)
    return "".join(answers)
