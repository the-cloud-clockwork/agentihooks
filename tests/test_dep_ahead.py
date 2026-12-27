"""A wide change is read on the processors the job may use, with the same tests named as by one processor."""

import re
import subprocess
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_cpu_quota, ci_test_plan, dep_ahead, dep_names
from tests.test_dep_names import LIMITS, TESTS, TREE, _manifest

CHANGE = ("scripts/limits.py", LIMITS, LIMITS.replace("LIMIT = 3", "LIMIT = 30"))
TEXTS = {f"{index}.py": f"text {index}" for index in range(3 * dep_ahead.SHARE + 1)} | {"bad.py": "bad"}


class Beside:
    """Stands in for the processes: each share is done, still waiting, or lost with its process."""

    started: list[int] = []
    given: list[str] = []
    state = "done"

    def __init__(self, count: int, **_: Any) -> None:
        self.started.append(count)

    def submit(self, work: Callable[[list[str]], list[Any]], share: list[str]) -> Future[list[Any]]:
        future: Future[list[Any]] = Future()
        self.given.extend(share)
        if self.state == "done":
            future.set_result(work(share))
        if self.state == "lost":
            future.set_exception(BrokenProcessPool("a process ended"))
        return future

    def shutdown(self, **_: Any) -> None:
        self.started.append(0)


@pytest.fixture
def beside(monkeypatch: pytest.MonkeyPatch) -> type[Beside]:
    for name, value in (("started", []), ("given", []), ("state", "done")):
        monkeypatch.setattr(Beside, name, value)
    monkeypatch.setattr(dep_ahead, "ProcessPoolExecutor", Beside)
    monkeypatch.setattr(dep_ahead, "processes", lambda: 3)
    return Beside


def _taken(state: str, beside: type[Beside]) -> tuple[dict[str, str | None], list[str]]:
    """What the owner gets for every text, and the texts it worked through itself."""
    here: list[str] = []
    beside.state = state

    def work(texts: list[str]) -> list[str | None]:
        here.extend(texts)
        return [text.upper() if text != "bad" else None for text in texts]

    ahead = dep_ahead.Ahead(work)
    ahead.start(TEXTS)
    here = [] if state == "done" else here
    found: dict[str, str | None] = {}
    for name in reversed(TEXTS):
        found |= ahead.take(name)
    ahead.close()
    return found, here


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_each_text_gets_its_own_answer_from_the_processes(beside: type[Beside]) -> None:
    wanted = {name: text.upper() if text != "bad" else None for name, text in TEXTS.items()}
    assert _taken("done", beside)[0] == wanted
    assert beside.given == list(TEXTS.values())
    assert beside.started == [3, 0]


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_owner_works_through_a_share_no_process_has_begun(beside: type[Beside]) -> None:
    found, here = _taken("waiting", beside)
    assert sorted(here) == sorted(TEXTS.values())
    assert found["0.py"] == "TEXT 0" and found["bad.py"] is None and len(found) == len(TEXTS)


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_after_a_lost_process_the_rest_is_left_to_the_owner_and_told_once(
    beside: type[Beside], capsys: pytest.CaptureFixture[str]
) -> None:
    found, here = _taken("lost", beside)
    assert len(found) == len(here) and 0 < len(found) <= dep_ahead.SHARE
    assert beside.started == [3, 0]
    assert capsys.readouterr().out.count("read ahead ended") == 1


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_a_job_of_one_processor_starts_no_process(beside: type[Beside], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dep_ahead, "processes", lambda: 1)
    assert _taken("done", beside) == ({}, [])
    assert beside.started == []


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
@pytest.mark.parametrize(("quota", "wanted"), [(2.0, 2), (0.5, 1), (16.0, dep_ahead.PROCESSES)])
def test_no_more_processes_than_the_limit_of_the_job(
    monkeypatch: pytest.MonkeyPatch, quota: float, wanted: int
) -> None:
    monkeypatch.setattr(ci_cpu_quota, "quota_cpus", lambda: quota)
    monkeypatch.setattr(dep_ahead.os, "sched_getaffinity", lambda _: set(range(32)))
    assert dep_ahead.processes() == wanted


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
@pytest.mark.parametrize("state", ["done", "waiting", "lost"])
@pytest.mark.parametrize("broken", ["none", "nobody uses it", "it is used"])
def test_files_read_ahead_name_the_same_tests(
    beside: type[Beside], monkeypatch: pytest.MonkeyPatch, broken: str, state: str
) -> None:
    beside.state = state
    tree = {**TREE, "scripts/limits.py": CHANGE[2]}
    if broken == "nobody uses it":
        tree["scripts/spare.py"] = "SPARE = (\n"
    if broken == "it is used":
        tree["scripts/derived.py"] = "from scripts.limits import LIMIT\nLIMIT = (\n"
    alone = dep_names.readers(_manifest(), [CHANGE], tree)
    assert beside.started == []
    monkeypatch.setattr(dep_names, "MANY", 1)
    assert dep_names.readers(_manifest(), [CHANGE], tree) == alone
    assert (alone == set(TESTS.values())) == (broken == "it is used")
    assert beside.started == [3, 0]


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_a_real_process_reads_a_file_as_this_one_does(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dep_ahead, "processes", lambda: 2)
    texts = {**TREE, "scripts/broken.py": "BROKEN = (\n"}
    ahead = dep_ahead.Ahead(dep_names.read_each)
    ahead.start(texts)
    for future, _ in list(ahead.shares.values()):
        future.result(timeout=60)
    found = {name: module for path in texts for name, module in ahead.take(path).items()}
    ahead.close()
    assert found == {**{path: dep_names.read(text) for path, text in TREE.items()}, "scripts/broken.py": None}


@pytest.mark.feature("gate-follows-changed-names")
@pytest.mark.parametrize("text", ["def a_1(b): return b.c['d e']\n\tf\x1cg", "naïve größe_2 = 'x·y'", ""])
def test_the_words_of_a_text_are_its_runs_of_word_characters(text: str) -> None:
    assert dep_names.words(text) == set(re.findall(r"\w+", text))


@pytest.fixture
def history(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A repository with the sample tree, then a change of a document, then one of a followed module."""

    def git(*args: str) -> str:
        named = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        return subprocess.run(
            ["git", "-C", str(tmp_path), *named, *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    commits: dict[str, str] = {}
    for name, files in (("base", TREE), ("document", {"docs/a.md": "a"}), ("code", {CHANGE[0]: CHANGE[2]})):
        for path, text in files.items():
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text(text)
        git("add", "-A")
        git("commit", "-q", "-m", name)
        commits[name] = git("rev-parse", "HEAD")
    return tmp_path, commits


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_tree_is_read_early_once_a_record_leaves_tests_to_reuse(
    beside: type[Beside], history: tuple[Path, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, commits = history
    causes = {"other": ".github/workflows/test.yml", commits["base"]: None}
    monkeypatch.setattr(ci_test_plan.dep_manifest, "global_change", lambda _repo, commit, _head: causes[commit])
    early = ci_test_plan.Early(repo, commits["code"])
    assert early.judged("other") == causes["other"]
    assert early.reading is None and beside.started == []
    assert early.judged(commits["base"]) is None and early.judged(commits["base"]) is None
    assert beside.started == [3]
    assert early.reading is not None and early.reading.tree == {**TREE, CHANGE[0]: CHANGE[2]}
    found = dep_names.readers_at(_manifest(), [CHANGE], Path("no repository"), "HEAD", early.reading)
    assert found == dep_names.readers(_manifest(), [CHANGE], early.reading.tree)
    early.close()
    assert beside.started == [3, 0]


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_nothing_is_read_early_for_a_change_without_code_or_a_commit_git_does_not_know(
    beside: type[Beside], history: tuple[Path, dict[str, str]]
) -> None:
    repo, commits = history
    assert dep_names.begun(repo, commits["base"], commits["document"]) is None
    assert dep_names.begun(repo, "a" * 40, commits["code"]) is None
    assert beside.started == []


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_one_reading_serves_every_record_and_is_closed_by_its_owner(
    beside: type[Beside], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dep_names, "MANY", 1)
    reading = dep_names.Reading({**TREE, CHANGE[0]: CHANGE[2]})
    first = dep_names.readers(_manifest(), [CHANGE], reading.tree, reading)
    given = list(beside.given)
    assert dep_names.readers(_manifest(), [CHANGE], reading.tree, reading) == first
    assert beside.given == given and beside.started == [3]
    reading.close()
    assert beside.started == [3, 0]
