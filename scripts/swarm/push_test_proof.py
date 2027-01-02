import re
from collections.abc import Callable, Iterable
from pathlib import PurePosixPath
from typing import Any

TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\S+Z\s*")
SUMMARY = re.compile(r"(?:=+ )?[1-9]\d* passed(?:, \d+ (?:skipped|xfailed|xpassed|warnings?))* in .+")
READ_FILES = 'read -ra files <<< "$FILES"'
PYTEST = {'python -m pytest -q "${files[@]}"', 'python -m pytest -v "${files[@]}"'}
PASSED = re.compile(r"^(tests/[^:\n]+\.py)::[^\n]+? PASSED(?: |$)", re.MULTILINE)


class MissingWorkflow(Exception):
    pass


DURATIONS = "tests/TEST_SECONDS.json"
SELECT = (
    "python -c 'import sys; from scripts import ci_select; ci_select.LEG_SECONDS = 200; "
    "sys.exit(ci_select.main(sys.argv[1:]))' "
    '--event pull_request --legs 4 --durations "$GITHUB_WORKSPACE/tests/TEST_SECONDS.json" '
    '--base "$BASE" --head HEAD --root "$GITHUB_WORKSPACE"'
)


def _durations(text: str) -> bool:
    lines = [TIMESTAMP.sub("", line).strip() for line in text.splitlines()]
    for block in "\n".join(lines).split("##[group]"):
        setup, ended, output = block.partition("##[endgroup]")
        commands = [" ".join(line.split()) for line in setup.replace("\\\n", "").splitlines()]
        if ended and SELECT in commands and "scope=selected" in output.splitlines():
            if re.search(r"^files_\d+=tests/\S+", output, re.MULTILINE):
                return True
    return False


def _selected(text: str) -> set[str]:
    lines = [TIMESTAMP.sub("", line).strip() for line in text.splitlines()]
    executed: set[str] = set()
    for block in "\n".join(lines).split("##[group]"):
        setup, ended, output = block.partition("##[endgroup]")
        commands = setup.splitlines()
        if not ended or READ_FILES not in commands or not PYTEST.intersection(commands):
            continue
        if not any(SUMMARY.fullmatch(line) for line in output.splitlines()):
            continue
        selected = {
            path for line in commands if line.startswith("FILES: ") for path in line.removeprefix("FILES: ").split()
        }
        executed.update(selected.intersection(PASSED.findall(output)))
    return executed


def missing(
    changed: set[str],
    runs: Iterable[dict[str, Any]],
    jobs: Callable[[dict[str, Any]], list[dict[str, Any]]],
    log: Callable[[int], str],
) -> tuple[set[str], list[str]]:
    direct = {path for path in changed if path.startswith("tests/") and PurePosixPath(path).name.startswith("test_")}
    if changed - direct - {DURATIONS}:
        return changed, ["the push log cannot prove consumers of test support files or scripts"]
    looked: list[str] = []
    pending = changed
    for run in runs:
        executed: set[str] = set()
        for job in jobs(run):
            if job["conclusion"] != "success":
                continue
            if re.fullmatch(r"tests(?: \(\d+\))?", job["name"]):
                executed.update(_selected(log(job["id"])))
            elif DURATIONS in changed and job["name"] == "select" and _durations(log(job["id"])):
                executed.add(DURATIONS)
        left = changed - executed
        if not left:
            return set(), []
        looked.append(f"run {run['id']}: its successful pytest jobs did not execute {', '.join(sorted(left))}")
        if len(left) < len(pending):
            pending = left
    return pending, looked or ["no green dev push holds the landed commit"]
