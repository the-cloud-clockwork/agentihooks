"""The agents whose landings are in a red Dev push round hear once of each error the round added."""

import json
import subprocess
import time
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
TYPE_ERROR, TEST_ERROR = "type errors in scripts/one.py", "tests/test_two.py::test_it"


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

    def round(self, run_id: int, jobs: dict[int, str], status: str = "completed") -> None:
        conclusion = ("failure" if jobs else "success") if status == "completed" else None
        self.runs.append(
            {
                "id": run_id,
                "status": status,
                "conclusion": conclusion,
                "head_sha": f"head{run_id}",
                "html_url": URL.format(run_id),
            }
        )
        self.failed[run_id] = [{"id": 1, "name": "Short set"}] + [
            {"id": job, "name": f"short / job {job} / execute_job"} for job in jobs
        ]
        self.logs.update(jobs)

    def __call__(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        path = argv[2]
        self.asked.append(path)
        rows: list[Any] = []
        if path.endswith("/logs"):
            log = self.logs[int(path.split("/")[-2])]
            if log is None:
                raise subprocess.CalledProcessError(1, argv, stderr="HTTP 404")
            return subprocess.CompletedProcess(argv, 0, log, "")
        if "/antoncore/" in path:
            if self.scheduled is None:
                raise subprocess.CalledProcessError(1, argv, stderr="HTTP 502")
            rows = [run for run in self.scheduled if f"event={run['event']}&" in path]
        elif "/jobs?" in path:
            rows = self.failed[int(path.split("/")[-2])]
        elif "/runs?" in path:
            rows = self.runs
        elif "/compare/" in path:
            rows = [*self.commits, *({"filename": name} for name in self.touching if "filename" in argv[-1])]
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


def _no_repository(_: SwarmConfig) -> str:
    return ""


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch) -> Swarm:
    monkeypatch.setattr(watch.release_wait, "repository", _no_repository)
    return Swarm()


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
