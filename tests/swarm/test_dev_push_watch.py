"""The agents whose landings are in a red Dev push round hear once of each error the round added."""

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import dev_push_watch as watch
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

SLUG = "sw"
URL = "https://github.com/o/r/actions/runs/{}"
NOW = 1_800_000_000_000
TYPE_LOG = "2026-12-24T12:00:00Z ##[error]scripts/one.py has 1 type errors, more than the 0 the base allows\n"
TEST_LOG = "2026-12-24T12:00:00Z FAILED tests/test_two.py::test_it[a] - AssertionError: no\n"
SELECT_JOB = 100_000
SELECT_LOG = "2026-12-24T12:00:00Z files_1=tests/test_one.py tests/test_two.py\n"
TYPE_ERROR, TEST_ERROR = "type errors in scripts/one.py", "tests/test_two.py::test_it"
LOST_ROUNDS = Path(__file__).parents[1] / "fixtures" / "dev_push" / "lost_runner_rounds.json"
FAILED_LEG = 161043975611
LEG_ERROR = (
    "tests/swarm/test_close_silent_store.py::test_a_step_the_server_missed_once_is_tried_again_and_nothing_is_left"
)
LEG_LOG = f"2026-12-27T08:44:51Z FAILED {LEG_ERROR}[waiting-miss5] - AssertionError: assert (2 >= 2 and 507 == 1)\n"


class GitHub:
    """The answers of gh api for one repository."""

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []
        self.failed: dict[int, list[dict[str, Any]]] = {}
        self.logs: dict[int, str | None] = {}
        self.commits: list[dict[str, str]] = []
        self.touching: dict[str, list[str]] = {}
        self.asked: list[str] = []
        self.scheduled: list[dict[str, Any]] | None = []
        self.own_scheduled: list[dict[str, Any]] = []
        self.ranged = False
        self.landed: dict[str, int] = {}
        self.selected: dict[int, str | None] = {}
        self.notes: dict[str, list[dict[str, str]]] = {}
        self.started: list[str] = []
        self.refused = False

    def saved(self, at: int) -> dict[str, Any]:
        """Add one of the two rounds of 27 December that lost runners, as GitHub listed its failed jobs."""
        found = json.loads(LOST_ROUNDS.read_text())[at]
        self.failed[found["id"]] = found.pop("jobs")
        self.notes.update(found.pop("notes"))
        self.logs.update({job["id"]: None for job in self.failed[found["id"]]})
        self.runs.append(found)
        return found

    def round(self, run_id: int, jobs: dict[int, str], status: str = "completed", conclusion: str = "") -> None:
        ended = conclusion or ("failure" if jobs else "success")
        self.landed[f"head{run_id}"] = len(self.commits)
        self.runs.append(
            {
                "id": run_id,
                "status": status,
                "conclusion": ended if status == "completed" else None,
                "head_sha": f"head{run_id}",
                "html_url": URL.format(run_id),
                "run_attempt": 1,
            }
        )
        self.failed[run_id] = [{"id": 1, "name": "Short set"}] + [
            {"id": job, "name": f"short / job {job} / execute_job"} for job in jobs
        ]
        self.logs.update(jobs)

    def __call__(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        path = argv[2]
        self.asked.append(path)
        jq = argv[argv.index("--jq") + 1] if "--jq" in argv else ""
        rows: list[Any] = []
        if path.endswith("/logs"):
            job = int(path.split("/")[-2])
            log = self.logs[job] if job in self.logs else self.selected.get(job - SELECT_JOB, SELECT_LOG)
            if log is None:
                raise subprocess.CalledProcessError(1, argv, stderr="HTTP 404")
            return subprocess.CompletedProcess(argv, 0, log, "")
        if path.endswith("/rerun-failed-jobs"):
            self.started += [path] if "POST" in argv else []
            if self.refused:
                raise subprocess.CalledProcessError(1, argv, stderr="HTTP 403")
        elif path.endswith("/annotations"):
            rows = self.notes.get(path.split("/")[-2], [])
        elif "/workflows/" in path and "select" not in jq:
            rows = self.runs
        elif "/actions/runs?event=" in path:
            if self.scheduled is None:
                raise subprocess.CalledProcessError(1, argv, stderr="HTTP 502")
            runs = self.scheduled if "/antoncore/" in path else self.own_scheduled
            rows = [run for run in runs if f"event={run['event']}&" in path]
        elif "/jobs?" in path:
            run_id = int(path.split("/")[-2])
            rows = [{"id": SELECT_JOB + run_id}] if "/ select /" in jq else self.failed[run_id]
        elif "/runs?" in path:
            rows = [run for run in self.runs if f'"{run["conclusion"] or run["status"]}"' in jq]
        elif "/compare/" in path:
            base = path.split("/compare/")[1].split("...")[0]
            commits = self.commits[self.landed.get(base, 0) :] if self.ranged else self.commits
            shas = {commit["sha"] for commit in commits}
            files = [name for name, by in self.touching.items() if not self.ranged or shas.intersection(by)]
            commits = commits if "--paginate" in argv else commits[:1]
            rows = [*commits, *({"filename": name} for name in files if "filename" in jq)]
        else:
            rows = [{"sha": sha} for sha in self.touching.get(path.split("path=")[1].split("&")[0], [])]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(row) for row in rows), "")


class Swarm:
    def __init__(self) -> None:
        from tests.store_double import StoreDouble

        self.store = RedisStore(StoreDouble())
        self.store.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))
        self.store.update(SLUG, state="running", autonomy="full")
        self.github = GitHub()
        self.tasks: list[dict[str, Any]] = []
        self.passes = 0

    def lander(self, sha: str, task: str, live: bool = True) -> str:
        """An agent whose commit of the round names its task; one that is not live left before the round ended."""
        name, seat = self.store.next_name(SLUG, "ci"), f"ci-{len(self.tasks) + 1}@{SLUG}"
        if live:
            self.store.start_execution(SLUG, AgentRecord(name, "ci", task, seat=seat, state="working"))
        self.tasks.append({"id": task, "state": "claimed" if live else "done", "claimed_by": name})
        self.github.commits.append({"sha": sha, "message": f"Change it; task {task}, refs #1"})
        return seat

    def refresh(self) -> list[str]:
        self.passes += 1
        now = NOW + self.passes * watch.REFRESH_MS
        return watch.refresh(SLUG, self.store.config(SLUG), self.store, {"tasks": self.tasks}, now, self.github)

    def mail(self, address: str) -> list[str]:
        return [item.text for item in InboxStore(self.store.redis).inbox(address)]


def _repository(_: SwarmConfig) -> str:
    return "o/r"


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch) -> Swarm:
    monkeypatch.setattr(watch.release_wait, "repository", _repository)
    return Swarm()


@pytest.mark.feature("repository-name-one-place")
def test_a_swarm_that_names_no_github_repository_is_said_so_and_never_read_by_its_folder(
    capsys: pytest.CaptureFixture[str],
) -> None:
    unnamed = Swarm()
    unnamed.lander("a", "t-one")
    unnamed.github.round(900, {7: TYPE_LOG})
    assert unnamed.refresh() == []
    assert unnamed.github.asked == []
    said = "dev push watch skipped, reading Dev push runs failed: /repo names no GitHub repository\n"
    assert capsys.readouterr().err == said


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_the_lander_of_the_file_hears_of_a_type_error_while_the_round_still_runs(swarm: Swarm) -> None:
    mine, other = swarm.lander("a", "t-one"), swarm.lander("b", "t-two")
    swarm.github.touching["scripts/one.py"] = ["a", "older"]
    swarm.github.round(900, {7: TYPE_LOG}, status="in_progress")
    swarm.refresh()
    swarm.refresh()
    (text,) = swarm.mail(mine)
    assert TYPE_ERROR in text and "t-one" in text and URL.format(900) in text
    assert swarm.mail(other) == []


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_every_lander_of_the_round_hears_of_an_error_no_landing_changed_the_file_of(swarm: Swarm) -> None:
    seats = [swarm.lander("a", "t-one"), swarm.lander("b", "t-two")]
    swarm.github.round(900, {7: TEST_LOG})
    swarm.refresh()
    for seat in seats:
        (text,) = swarm.mail(seat)
        assert TEST_ERROR in text and "one of the 2" in text


def _pytest_log(**failures: str) -> str:
    """The log of a job whose tests failed, each with the text its section of the pytest report holds."""
    sections = [
        f"{f' {name} ':_^80}\n[gw1] linux -- Python 3.12.15 /opt/venv/bin/python\n"
        f"tests/test_two.py:7: in {name.split('[')[0]}\n    assert found == []\n{text}"
        for name, text in failures.items()
    ]
    ends = [f"FAILED tests/test_two.py::{name} - assert" for name in failures]
    warned = "= warnings summary =\n  /home/runner/_work/r/r/scripts/two.py:1: DeprecationWarning: old"
    lines = "\n".join(["= FAILURES =", *sections, warned, "= short test summary info =", *ends]).splitlines()
    return "".join(f"2026-12-24T12:00:00.1234567Z {line}\n" for line in lines)


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
@pytest.mark.parametrize(
    "named",
    [
        "scripts/one.py:3: in find\n    raise KeyError(name)\nE   KeyError: 'x'",
        "E     Left contains one more item: '/home/runner/_work/r/r/scripts/one.py:838: x'",
        "E   AssertionError: {'redis': 'scripts.one'}",
    ],
    ids=["traceback", "runner-path", "dotted-name"],
)
def test_only_the_lander_of_the_module_a_failure_names_hears_of_it(swarm: Swarm, named: str) -> None:
    mine, other = swarm.lander("a", "t-one"), swarm.lander("b", "t-two")
    swarm.github.touching = {"scripts/one.py": ["a", "older"], "scripts/two.py": ["b"]}
    swarm.github.round(900, {7: _pytest_log(**{"test_it[a b]": named})})
    swarm.refresh()
    (text,) = swarm.mail(mine)
    assert TEST_ERROR in text and "one of the 1" in text
    assert swarm.mail(other) == []
    assert not any("path=scripts/two.py" in path for path in swarm.github.asked)


@pytest.mark.wall_clock
@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_long_test_name_and_an_unclosed_heading_are_read_in_linear_time(swarm: Swarm) -> None:
    mine, other = swarm.lander("a", "t-one"), swarm.lander("b", "t-two")
    swarm.github.touching = {"scripts/one.py": ["a"], "scripts/two.py": ["b"]}
    unclosed = f"2026-12-24T12:00:00Z _ {'[a' * 20_000}\n"
    swarm.github.round(900, {7: unclosed + _pytest_log(test_it="scripts/one.py:3: in find")})
    started = time.perf_counter()
    swarm.refresh()
    assert watch.FILE.findall(f"tests/test_two.py::{'a' * 40_000}") == ["tests/test_two.py"]
    assert time.perf_counter() - started < 1
    assert len(swarm.mail(mine)) == 1 and swarm.mail(other) == []


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("'/home/runner/_work/r/r/scripts/one.py'", ["scripts/one.py"]),
        ('"/root/a/a/scripts/one.py" /root/b/b/scripts/two.py', ["scripts/one.py", "scripts/two.py"]),
        ("prefix/root/a/a/scripts/one.py", []),
        ("/root/a/a/scripts/one.py/b/b/scripts/two.py", ["scripts/two.py"]),
        ("//r/r/scripts/one.py", ["scripts/one.py"]),
        ("/r/r/scripts/one.py", []),
        ("/root/r/s/scripts/one.py", []),
        ("/root/a/a/ignored scripts/two.py", ["scripts/two.py"]),
        ("/root/a/A/scripts/one.py", []),
    ],
)
def test_checkout_paths_keep_the_same_named_files(text: str, expected: list[str]) -> None:
    assert watch._named(text, ["scripts/one.py", "scripts/two.py"]) == expected


@pytest.mark.wall_clock
@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_forty_thousand_slashes_are_read_in_linear_time(swarm: Swarm) -> None:
    mine, other = swarm.lander("a", "t-one"), swarm.lander("b", "t-two")
    swarm.github.touching = {"scripts/one.py": ["a"], "scripts/two.py": ["b"]}
    failure = f"{'/' * 40_000}\n'/home/runner/_work/r/r/scripts/one.py:3: in find'"
    swarm.github.round(900, {7: _pytest_log(test_it=failure)})
    started = time.perf_counter()
    swarm.refresh()
    elapsed = time.perf_counter() - started
    (text,) = swarm.mail(mine)
    assert TEST_ERROR in text and "Your landing of t-one" in text
    assert swarm.mail(other) == []
    assert elapsed < 1


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_failure_that_names_no_module_of_the_round_still_reaches_every_lander(swarm: Swarm) -> None:
    mine, other = swarm.lander("a", "t-one"), swarm.lander("b", "t-two")
    swarm.github.touching = {"scripts/one.py": ["a"], "scripts/two.py": ["b"]}
    unnamed = (
        "E   AssertionError: scripts/unchanged.py tests/scripts/one.py scripts.one_more scripts/one.pyi\n"
        "----------------------------- Captured stdout call -----------------------------\nscripts/one.py ran"
    )
    failures = {"test_named[a b]": "E   KeyError: scripts.one.find", "test_unnamed[c d]": unnamed}
    swarm.github.round(900, {7: _pytest_log(**failures)})
    swarm.refresh()
    heard = "".join(swarm.mail(mine))
    assert "::test_named" in heard and "::test_unnamed" in heard
    (text,) = swarm.mail(other)
    assert "::test_unnamed" in text and "::test_named" not in text and "one of the 2" in text


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_failure_that_names_more_modules_than_a_pass_reads_reaches_every_lander(swarm: Swarm) -> None:
    seats = [swarm.lander("a", "t-one"), swarm.lander("b", "t-two")]
    swarm.github.touching = {f"scripts/m{n}.py": ["a"] for n in range(watch.PATHS_A_PASS)}
    swarm.github.round(900, {7: _pytest_log(test_it="E   " + " ".join(swarm.github.touching))})
    swarm.refresh()
    assert [len(swarm.mail(seat)) for seat in seats] == [1, 1]
    assert sum("path=" in path for path in swarm.github.asked) == watch.PATHS_A_PASS


PAGE_LOG = _pytest_log(test_it="E   Left contains one more item: Hit(path='docs/page.md', line=185, rule='lab-name')")


@pytest.fixture
def ranged(swarm: Swarm) -> Swarm:
    """A swarm whose GitHub compares only the commits landed after the base, with a page one landing changed."""
    swarm.github.ranged = True
    swarm.github.touching = {"docs/page.md": ["a"], "scripts/two.py": ["b"]}
    return swarm


def _landed_first(text: str, first: str, *others: str) -> bool:
    listed = text.split("likeliest first: ")[1].split(".")[0].split(", ")
    return listed[0] == first and sorted(listed[1:]) == sorted(others)


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
@pytest.mark.parametrize("page", ["docs/page.md", "README.md"])
def test_the_lander_of_a_page_in_a_cancelled_round_hears_of_the_red_round_after_it(ranged: Swarm, page: str) -> None:
    ranged.github.touching[page] = ["a"]
    ranged.github.round(900, {})
    mine = ranged.lander("a", "t-one")
    ranged.github.round(901, {}, conclusion="cancelled")
    other = ranged.lander("b", "t-two")
    ranged.github.round(902, {7: PAGE_LOG.replace("docs/page.md", page)})
    ranged.refresh()
    (text,) = ranged.mail(mine)
    assert TEST_ERROR in text and "one of the 1" in text and _landed_first(text, "t-one", "t-two")
    assert ranged.mail(other) == []


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_landing_behind_a_red_round_hears_of_an_error_that_round_did_not_show(ranged: Swarm) -> None:
    ranged.github.round(900, {})
    mine = ranged.lander("a", "t-one")
    ranged.github.round(901, {7: TYPE_LOG})
    ranged.refresh()
    other = ranged.lander("b", "t-two")
    ranged.github.round(902, {8: PAGE_LOG})
    ranged.refresh()
    texts = [text for text in ranged.mail(mine) if TEST_ERROR in text]
    assert len(texts) == 1 and _landed_first(texts[0], "t-one", "t-two")
    assert ranged.mail(other) == []


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_landing_behind_a_green_round_that_did_not_run_the_test_hears_of_it(ranged: Swarm) -> None:
    ranged.github.round(899, {})
    mine = ranged.lander("a", "t-one")
    ranged.github.round(900, {})
    ranged.github.selected[900] = "2026-12-24T12:00:00Z files_1=tests/test_one.py\n"
    other = ranged.lander("b", "t-two")
    ranged.github.round(901, {7: PAGE_LOG, 8: TYPE_LOG})
    ranged.refresh()
    (text,) = ranged.mail(mine)
    assert TEST_ERROR in text and TYPE_ERROR not in text and _landed_first(text, "t-one", "t-two")
    (text,) = ranged.mail(other)
    assert TYPE_ERROR in text and TEST_ERROR not in text


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
@pytest.mark.parametrize("log", [None, SELECT_LOG], ids=["unreadable", "ran-the-test"])
def test_the_search_ends_at_a_green_round_that_ran_the_test_or_hides_its_selection(
    ranged: Swarm, log: str | None
) -> None:
    ranged.github.round(899, {})
    before = ranged.lander("a", "t-one")
    ranged.github.round(900, {})
    ranged.github.selected[900] = log
    after = ranged.lander("b", "t-two")
    ranged.github.round(901, {7: PAGE_LOG})
    ranged.refresh()
    assert ranged.mail(before) == [] and len(ranged.mail(after)) == 1


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_each_failed_test_is_looked_for_since_the_green_round_that_ran_its_own_file(ranged: Swarm) -> None:
    ranged.github.round(898, {})
    mine = ranged.lander("a", "t-one")
    ranged.github.round(899, {})
    ranged.github.selected[899] = "2026-12-24T12:00:00Z files_3=tests/test_two.py::test_it tests/test_two.py::test_b\n"
    ranged.github.round(900, {})
    ranged.github.selected[900] = "2026-12-24T12:00:00Z files_1=tests/test_one.py\n"
    other = ranged.lander("b", "t-two")
    ranged.github.round(901, {7: PAGE_LOG, 8: PAGE_LOG.replace("tests/test_two.py", "tests/test_three.py")})
    ranged.github.selected[898] = "2026-12-24T12:00:00Z files_1=tests/test_three.py\n"
    ranged.refresh()
    (text,) = ranged.mail(mine)
    assert "tests/test_three.py::test_it" in text and TEST_ERROR not in text
    (text,) = ranged.mail(other)
    assert TEST_ERROR in text and "tests/test_three.py" not in text


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_test_no_green_round_ran_is_looked_for_in_a_few_rounds_only(ranged: Swarm) -> None:
    oldest = ranged.lander("a", "t-one")
    for run_id in range(900, 902 + watch.GREENS_A_PASS):
        ranged.github.round(run_id, {})
        ranged.github.selected[run_id] = ""
    newest = ranged.lander("b", "t-two")
    ranged.github.round(950, {7: TEST_LOG})
    ranged.refresh()
    assert sum(f"/jobs/{SELECT_JOB // 1000}" in path for path in ranged.github.asked) == watch.GREENS_A_PASS
    assert ranged.mail(oldest) == [] and len(ranged.mail(newest)) == 1


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_a_cancelled_round_behind_a_newer_one_tells_nobody(ranged: Swarm, status: str) -> None:
    ranged.github.round(900, {})
    seat = ranged.lander("a", "t-one")
    ranged.github.round(901, {7: PAGE_LOG}, conclusion="cancelled")
    ranged.github.round(902, {}, status=status)
    assert _passes(ranged) == [] and ranged.mail(seat) == []


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_failure_of_the_newest_round_is_told_once_though_the_round_was_cancelled(ranged: Swarm) -> None:
    ranged.github.round(900, {})
    seat = ranged.lander("a", "t-one")
    ranged.github.round(901, {7: PAGE_LOG}, conclusion="cancelled")
    _passes(ranged)
    (text,) = ranged.mail(seat)
    assert TEST_ERROR in text and URL.format(901) in text and ranged.github.started == []


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_cancelled_round_that_starts_again_is_read_to_its_end(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    swarm.github.round(901, {}, conclusion="cancelled")
    assert _passes(swarm) == []
    swarm.github.runs[-1] |= {"conclusion": "failure", "run_attempt": 2}
    swarm.github.failed[901] = [{"id": 8, "name": "short / job 8 / execute_job"}]
    swarm.github.logs[8] = TEST_LOG
    _passes(swarm)
    (text,) = swarm.mail(seat)
    assert TEST_ERROR in text


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_cancelled_round_repairs_no_error_the_round_before_held(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    swarm.github.round(900, {7: TYPE_LOG})
    _passes(swarm)
    swarm.github.round(901, {8: TEST_LOG}, conclusion="cancelled")
    _passes(swarm)
    swarm.github.round(902, {9: TYPE_LOG})
    _passes(swarm)
    texts = swarm.mail(seat)
    assert len(texts) == 2 and sum(TYPE_ERROR in text for text in texts) == 1


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_an_error_the_last_finished_round_held_is_not_told_again_until_it_was_repaired(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    swarm.github.round(900, {7: TYPE_LOG})
    swarm.refresh()
    swarm.github.round(901, {8: TYPE_LOG, 9: TEST_LOG})
    swarm.refresh()
    first, second = sorted(swarm.mail(seat), key=lambda text: URL.format(901) in text)
    assert TYPE_ERROR in first and TYPE_ERROR not in second and TEST_ERROR in second
    swarm.github.round(902, {})
    swarm.github.round(903, {10: TYPE_LOG})
    swarm.refresh()
    assert len(swarm.mail(seat)) == 3


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_commit_that_names_two_tasks_reaches_the_landers_of_both(swarm: Swarm) -> None:
    seats = [swarm.lander("a", "t-one"), swarm.lander("a", "t-two")]
    swarm.github.commits = [{"sha": "a", "message": "Change it; task t-one, refs #1; task t-two, refs #2"}]
    swarm.github.round(900, {7: TEST_LOG})
    swarm.refresh()
    assert [len(swarm.mail(seat)) for seat in seats] == [1, 1]


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_the_master_hears_of_an_error_whose_lander_has_left(swarm: Swarm) -> None:
    swarm.lander("a", "t-one", live=False)
    swarm.github.round(900, {7: TEST_LOG})
    actions = swarm.refresh()
    (address,) = [action.split()[1].rstrip(":") for action in actions]
    assert address.startswith("master")
    (text,) = swarm.mail(address)
    assert "No live agent holds t-one" in text and TEST_ERROR in text


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_the_master_hears_of_an_error_beside_the_landers_when_a_landing_names_no_task(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    swarm.github.commits.append({"sha": "b", "message": "Shorten the rule"})
    swarm.github.round(900, {7: TEST_LOG})
    actions = swarm.refresh()
    (address,) = [told for action in actions if (told := action.split()[1].rstrip(":")) != seat]
    assert address.startswith("master")
    (text,) = swarm.mail(address)
    assert watch.UNNAMED in text and TEST_ERROR in text
    assert "one of the 2" in swarm.mail(seat)[0]


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_job_that_ended_on_a_network_outage_blames_no_landing(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    upload = 'Z failed commit on ref "layer": failed to do request: Put "https://ghcr.io/v2/": net/http: timeout\n'
    ended = "Z ##[error]Process completed with exit code 1.\n"
    swarm.github.round(900, {7: upload + ended, 8: upload + "Z built\n" * watch.OUTAGE_LINES + ended})
    swarm.refresh()
    (text,) = swarm.mail(seat)
    assert "the job short / job 8" in text and "job 7" not in text
    swarm.github.round(901, {9: upload + ended})
    assert swarm.refresh() == []


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_log_unreadable_three_times_is_told_by_job_name(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    swarm.github.round(900, {7: ""})
    swarm.github.logs[7] = None
    for _ in range(watch.LOG_TRIES - 1):
        assert swarm.refresh() == []
    swarm.refresh()
    (text,) = swarm.mail(seat)
    assert "the job short / job 7" in text


@pytest.mark.feature("dev-push-red-round-tells-its-landers")
def test_a_round_with_many_failed_jobs_is_read_over_several_passes(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    logs = {n: TEST_LOG.replace("test_it", f"test_{n}") for n in range(10, 11 + watch.LOGS_A_PASS)}
    swarm.github.round(900, logs)
    swarm.refresh()
    assert sum(path.endswith("/logs") for path in swarm.github.asked) == watch.LOGS_A_PASS
    swarm.refresh()
    swarm.refresh()
    assert sum(path.endswith("/logs") for path in swarm.github.asked) == len(logs)
    assert all(f"::test_{n}" in "".join(swarm.mail(seat)) for n in logs)


SLAVE = f"slave@{SLUG}"
AGAIN = "repos/{{owner}}/{{repo}}/actions/runs/{}/rerun-failed-jobs"


@pytest.fixture
def slave(swarm: Swarm) -> None:
    name = "slave@abcdef-0003"
    swarm.store.put_agent(SLUG, AgentRecord(name, "slave", "slave", seat=SLAVE, state="working"))
    swarm.store.seats.occupy(SLAVE, name, at=2)


def _passes(swarm: Swarm, count: int = 4) -> list[str]:
    return [action for _ in range(count) for action in swarm.refresh()]


@pytest.mark.usefixtures("slave")
@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
@pytest.mark.parametrize("begun", [True, False], ids=["as-saved", "no-step-listed"])
def test_a_round_that_lost_its_runner_asks_no_landing_and_starts_again_once(swarm: Swarm, begun: bool) -> None:
    seat = swarm.lander("a", "t-one")
    lost = swarm.github.saved(0)
    if not begun:
        swarm.github.failed[lost["id"]][0]["steps"] = []
    told = _passes(swarm)
    assert swarm.mail(seat) == [] and len(told) == 1
    (text,) = swarm.mail(SLAVE)
    assert text.startswith("Runner lost") and lost["html_url"] in text
    assert "worker-image on anton-oss-rsw6s-runner-lfvgj" in text and "started again" in text
    assert swarm.github.started == [AGAIN.format(lost["id"])]


@pytest.mark.usefixtures("slave")
@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
def test_only_the_failed_test_of_a_mixed_round_asks_its_landings(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    lost = swarm.github.saved(1)
    swarm.github.logs[FAILED_LEG] = LEG_LOG
    _passes(swarm)
    (asked,) = swarm.mail(seat)
    assert LEG_ERROR in asked and "the job" not in asked
    (text,) = swarm.mail(SLAVE)
    legs = [f"short / tests leg {leg} on anton-oss-rsw6s-runner-" for leg in (7, 12, 14, 15, 17, 18)]
    assert all(name in text for name in [*legs, "short / type-gate-tree on anton-oss-rsw6s-runner-z6vxs"])
    assert "7 in all" in text and "leg 16" not in text and "Short set" not in text
    assert swarm.github.started == [AGAIN.format(lost["id"])]


@pytest.mark.usefixtures("slave")
@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
@pytest.mark.parametrize(
    ("status", "conclusion", "starts"),
    [("queued", None, 0), ("completed", "success", 0), ("completed", "cancelled", 1)],
)
def test_a_lost_round_behind_a_newer_one_is_not_started_again(
    swarm: Swarm, status: str, conclusion: str | None, starts: int
) -> None:
    lost = swarm.github.saved(0)
    swarm.github.runs.append({**lost, "id": lost["id"] + 1, "status": status, "conclusion": conclusion})
    swarm.github.failed[lost["id"] + 1] = []
    swarm.store.redis.set(watch.key(SLUG, "done"), 1)
    _passes(swarm)
    (text,) = swarm.mail(SLAVE)
    assert len(swarm.github.started) == starts and ("newer round" in text) == (not starts)


@pytest.mark.usefixtures("slave")
@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
def test_the_second_attempt_of_a_lost_round_is_read_and_not_started_again(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    lost = swarm.github.saved(0)
    _passes(swarm)
    again = {**swarm.github.failed[lost["id"]][0], "id": 5}
    failed = {"id": 6, "name": "short / job 6 / execute_job"}
    swarm.github.failed[lost["id"]] = [again, failed]
    swarm.github.notes["5"] = [{"message": "The self-hosted runner lost communication with the server."}]
    swarm.github.logs[6] = TEST_LOG
    lost["run_attempt"] = 2
    _passes(swarm)
    (asked,) = swarm.mail(seat)
    assert TEST_ERROR in asked and len(swarm.github.started) == 1
    assert ["before" in text for text in sorted(swarm.mail(SLAVE), key=lambda text: "before" in text)] == [False, True]


@pytest.mark.usefixtures("slave")
@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
def test_a_refused_start_is_told_and_the_round_is_done(swarm: Swarm) -> None:
    swarm.github.refused = True
    lost = swarm.github.saved(0)
    _passes(swarm)
    (text,) = swarm.mail(SLAVE)
    assert "by hand" in text and len(swarm.github.started) == 1
    assert int(swarm.store.redis.get(watch.key(SLUG, "done")) or 0) == lost["id"]


@pytest.mark.usefixtures("slave")
@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
@pytest.mark.parametrize("told", ["failed step", "other note"])
def test_a_job_whose_step_failed_or_whose_runner_is_not_known_lost_asks_its_landings(swarm: Swarm, told: str) -> None:
    seat = swarm.lander("a", "t-one")
    lost = swarm.github.saved(0)
    (job,) = swarm.github.failed[lost["id"]]
    if told == "failed step":
        job["steps"][0]["conclusion"] = "failure"
    else:
        swarm.github.notes[str(job["id"])] = [{"message": "Process completed with exit code 1."}]
    swarm.github.logs[job["id"]] = TEST_LOG
    _passes(swarm)
    (asked,) = swarm.mail(seat)
    assert TEST_ERROR in asked and swarm.mail(SLAVE) == [] and swarm.github.started == []


@pytest.mark.usefixtures("slave")
@pytest.mark.feature("dev-push-lost-runner-blames-nobody")
def test_an_error_held_before_a_lost_round_is_not_told_again_after_it(swarm: Swarm) -> None:
    seat = swarm.lander("a", "t-one")
    swarm.github.round(900, {7: TEST_LOG})
    swarm.refresh()
    lost = swarm.github.saved(0)
    swarm.github.round(lost["id"] + 1, {8: TEST_LOG})
    _passes(swarm)
    assert len(swarm.mail(seat)) == 1 and len(swarm.mail(SLAVE)) == 1


def _agentihooks(_: SwarmConfig) -> str:
    return "The-Cloud-Clockwork/agentihooks"


def _scheduled(run_id: int, **fields: str | None) -> dict[str, Any]:
    """A run of an antoncore workflow, failed in its schedule run unless the fields say otherwise."""
    return {
        "id": run_id,
        "name": f"Audit {run_id}",
        "event": "schedule",
        "actor": "someone",
        "conclusion": "failure",
        "html_url": URL.format(run_id),
        **fields,
    }


@pytest.fixture
def audited(swarm: Swarm, monkeypatch: pytest.MonkeyPatch) -> Swarm:
    monkeypatch.setattr(watch.release_wait, "repository", _agentihooks)
    return swarm


@pytest.mark.feature("antoncore-scheduled-run-failure-told")
@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"conclusion": "timed_out"},
        {"event": "workflow_dispatch", "actor": "github-actions[bot]"},
    ],
    ids=["schedule", "timed-out", "dispatched-by-its-schedule"],
)
def test_the_master_hears_once_of_a_failed_scheduled_run(audited: Swarm, fields: dict[str, str]) -> None:
    audited.github.scheduled = [_scheduled(70, **fields)]
    told = [action for _ in range(12) for action in audited.refresh()]
    (address,) = [action.split()[1].rstrip(":") for action in told]
    assert address.startswith("master")
    (text,) = audited.mail(address)
    assert "Audit 70" in text and URL.format(70) in text


@pytest.mark.feature("lab-sandbox-daily")
def test_the_master_hears_once_of_a_failed_scheduled_run_of_this_repository(audited: Swarm) -> None:
    audited.github.own_scheduled = [
        _scheduled(80, name="Lab sandbox", actor="tcc-main-ci[bot]"),
        _scheduled(81, conclusion="success"),
        _scheduled(82, event="workflow_dispatch"),
    ]
    told = [action for _ in range(12) for action in audited.refresh()]
    (address,) = [action.split()[1].rstrip(":") for action in told]
    assert address.startswith("master")
    (text,) = audited.mail(address)
    assert "Lab sandbox of the-cloud-clockwork/agentihooks failed" in text and URL.format(80) in text


@pytest.mark.feature("antoncore-scheduled-run-failure-told")
def test_a_run_that_did_not_fail_or_a_person_started_is_told_to_nobody(audited: Swarm) -> None:
    audited.github.scheduled = [
        _scheduled(70, conclusion="success"),
        _scheduled(71, conclusion=None),
        _scheduled(72, event="workflow_dispatch"),
    ]
    assert audited.refresh() == []
    assert any("/antoncore/" in path for path in audited.github.asked)


@pytest.mark.feature("antoncore-scheduled-run-failure-told")
def test_only_runs_of_the_last_two_days_are_asked_for(audited: Swarm) -> None:
    audited.refresh()
    asked = [path for path in audited.github.asked if "/antoncore/" in path]
    assert len(asked) == 2
    assert all("created=%3E%3D2027-01-13&" in path for path in asked)


@pytest.mark.feature("antoncore-scheduled-run-failure-told")
def test_a_swarm_on_another_repository_reads_no_scheduled_run(swarm: Swarm) -> None:
    swarm.github.scheduled = [_scheduled(70)]
    assert swarm.refresh() == []
    assert not any("/antoncore/" in path for path in swarm.github.asked)


@pytest.mark.feature("antoncore-scheduled-run-failure-told")
def test_unreadable_scheduled_runs_leave_the_push_round_told(audited: Swarm) -> None:
    seat = audited.lander("a", "t-one")
    audited.github.scheduled = None
    audited.github.round(900, {7: TYPE_LOG})
    audited.refresh()
    (text,) = audited.mail(seat)
    assert TYPE_ERROR in text
