"""Whether a test pins the failure a promotion fixer was filed for, read from the commits on dev after its red run.

A fixer that carries the regression contract is pinned by a commit that names it, or its issue, and adds or changes a
test. When a unit test failed, any commit that changes that very test pins it too. A finding of the lint job or of the
Sonar gate needs no new test, since the check that found it stays, and neither does a job no runner took. A fixer
without the contract was filed before it and closes as it did then.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from typing import Any, NamedTuple

from scripts.swarm import dev_red, done_gate

CONTRACT = {"regression": "yes"}
UNIT_TEST = "unit test "
TEST_FILE = re.compile(r"tests/(?:.+/)?test_[^/]+\.py")
DEFINED = re.compile(r"(?:async )?def (\w+)|\s+(?:async )?def (test\w*)")
FAILED_IN = re.compile(r"failed in the job (.+?) at commit ([0-9a-f]{40}): ")
PER_PAGE = 100
PAGES = 10
COMMITS = f"repos/{{{{owner}}}}/{{{{repo}}}}/commits?sha={{head}}&per_page={PER_PAGE}&page={{page}}"
COMMITS_JQ = ".[] | {sha, message: .commit.message} | @json"
TOUCHED = f"repos/{{{{owner}}}}/{{{{repo}}}}/commits?sha={{head}}&path={{path}}&per_page={PER_PAGE}"
TOUCHED_JQ = ".[] | {sha} | @json"
FILES = f"repos/{{{{owner}}}}/{{{{repo}}}}/commits/{{sha}}?per_page={PER_PAGE}"
FILES_JQ = ".files[] | select(.additions > 0) | {filename, patch} | @json"
MISSING = (
    "A later dev gate run passed, but no commit on dev pins this failure with a test, so this task stays open. "
    "Missing: {test}."
)
CHANGED_TEST = "a change to the test that failed, {link}, or a commit naming this task that brings another test"
NAMED_TEST = "a commit naming this task that adds or changes a test for {job}"

LINT, SONAR = "lint", ("sonar", "sonar hand off")
SONAR_FINDING = "Quality Gate has FAILED"
COVERAGE = "coverage"
UNTAKEN = "Its cause: no runner with the label "
STANDING = (
    "A later dev gate run passed, and the check that found it stays in every gate run, so the swarm closed this "
    "promotion task without a new test."
)
NO_RUNNER = (
    "A later dev gate run passed, and no code had failed since no runner took the job, so the swarm closed this "
    "promotion task without a new test."
)

Read = Callable[[str, str, tuple[str, ...]], list[dict[str, Any]]]


class Verdict(NamedTuple):
    """Whether a green run closes a fixer, and the words its task gets when they differ from the usual ones."""

    closes: bool
    text: str = ""


class Pins:
    """The tests that pin the fixers one green run may close, among the newest commits on dev up to its head."""

    def __init__(self, head: str, site: str, read: Read) -> None:
        self.head, self.site, self.read = head, site, read
        self.unread = False
        self._commits: list[dict[str, Any]] = []
        self._at: dict[str, int] = {}
        self._page = 1
        self._files: dict[str, list[dict[str, Any]]] = {}
        self._touched: dict[str, list[dict[str, Any]]] = {}

    def judge(self, task: dict[str, Any]) -> Verdict:
        """Judge one fixer. An open one gets the words that name its missing test, or none when GitHub did not answer;
        after one failed read no other fixer of the run is read."""
        contract: dict[str, Any] = task.get("contract") or {}
        if contract.get("regression") != CONTRACT["regression"]:
            return Verdict(True)
        text = task.get("description") or ""
        found = FAILED_IN.search(text)
        job, red = found.groups() if found else ("", "")
        if why := _needs_none(job, text[found.end() :] if found else ""):
            return Verdict(True, why)
        test = job.removeprefix(UNIT_TEST).split("[")[0] if job.startswith(UNIT_TEST) else ""
        if self.unread:
            return Verdict(False)
        try:
            if self._pinned(task, test, red):
                return Verdict(True)
        except dev_red.READ_ERRORS as exc:
            self.unread = True
            error = getattr(exc, "stderr", None) or str(exc)
            print(f"promotion fixers stay open, reading the commits on dev failed: {error}", file=sys.stderr)
            return Verdict(False)
        if test:
            named = CHANGED_TEST.format(link=f"{self.site}/blob/dev/{test.replace('::', '#', 1)}")
        else:
            named = NAMED_TEST.format(job=task["title"].partition(": ")[2] or "it")
        return Verdict(False, MISSING.format(test=named))

    def _pinned(self, task: dict[str, Any], test: str, red: str) -> bool:
        since = self._since(red)
        own = [commit["sha"] for commit in since if done_gate.names_task(task, commit["message"], self.site)]
        if any(TEST_FILE.fullmatch(row["filename"]) for sha in own for row in self._changed(sha)):
            return True
        if not test:
            return False
        path, _, name = test.partition("::")
        after = {commit["sha"] for commit in since}
        if path not in self._touched:
            self._touched[path] = self.read(TOUCHED.format(head=self.head, path=path), TOUCHED_JQ, ())
        return any(
            row["filename"] == path and _changes(row.get("patch") or "", name.rpartition("::")[2])
            for commit in self._touched[path]
            if commit["sha"] in after
            for row in self._changed(commit["sha"])
        )

    def _since(self, red: str) -> list[dict[str, Any]]:
        """The commits newer than the red one, or every commit read when it is older than PAGES pages: an earlier
        green run judged those before."""
        while red not in self._at and self._page <= PAGES:
            rows = self.read(COMMITS.format(head=self.head, page=self._page), COMMITS_JQ, ())
            self._at.update({row["sha"]: len(self._commits) + n for n, row in enumerate(rows)})
            self._commits += rows
            self._page = self._page + 1 if len(rows) == PER_PAGE else PAGES + 1
        return self._commits[: self._at.get(red, len(self._commits))]

    def _changed(self, sha: str) -> list[dict[str, Any]]:
        if sha not in self._files:
            self._files[sha] = self.read(FILES.format(sha=sha), FILES_JQ, ("--paginate",))
        return self._files[sha]


def _needs_none(job: str, cause: str) -> str:
    """Why a green run closes this failure without a new test, or '' for one that needs it and one it cannot tell."""
    if UNTAKEN in cause:
        return NO_RUNNER
    finding = job in SONAR and SONAR_FINDING in cause and COVERAGE not in cause.lower()
    return STANDING if job == LINT or finding else ""


def _changes(patch: str, name: str) -> bool:
    """Whether the patch adds a line to the named test or its decorators; no name stands for the whole file."""
    inside, added, decorated = "", False, False
    for line in patch.splitlines():
        if line.startswith("-"):
            continue
        hunk = line.startswith("@@")
        text = line.split("@@", 2)[2][1:] if hunk else line[1:]
        if hunk:
            inside, added, decorated = "", False, False
        elif text.lstrip().startswith("@") and not decorated:
            inside, added, decorated = "", False, True
        elif text[:1].strip() and text[0] not in ")]}" and not decorated:
            inside, added = "", False
        if found := DEFINED.match(text):
            inside, added, decorated = found[1] or found[2], added and decorated, False
        added = added or (line.startswith("+") and bool(text.strip()))
        if added and name in ("", inside):
            return True
    return False
