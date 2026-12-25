import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from scripts.ci_lab import lab_records, relay, scheduler, shadow_report, worktrees
from scripts.ci_lab.delivery import CLASSES
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.worktrees import Mirror
from scripts.dep_manifest import _git
from tests.ci_lab.test_scheduler import (
    ACTORS,
    APP_SETTINGS,
    Consumer,
    Expander,
    FakeKube,
    Inbox,
    Poster,
    fake_redis,
)
from tests.ci_lab.test_scheduler import origin as origin

Start = Callable[[dict[int, Exception]], tuple[scheduler.Scheduler, int]]


def refused(name: str) -> Callable[..., Any]:
    """Return a stand in for a dependency the scheduler must not build before its GitHub App settings hold."""

    def build(*_arguments: Any, **_options: Any) -> Any:
        raise AssertionError(f"the scheduler built its {name} before checking its GitHub App settings")

    return build


@pytest.mark.feature("lab-scheduler-github-app-settings-on-start")
@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        ({}, "GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_PRIVATE_KEY"),
        ({"GITHUB_APP_INSTALLATION_ID": "2"}, "GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY"),
        ({"GITHUB_APP_ID": "1", "GITHUB_APP_PRIVATE_KEY": "fixture"}, "GITHUB_APP_INSTALLATION_ID"),
        (APP_SETTINGS | {"GITHUB_APP_ID": ""}, "GITHUB_APP_ID"),
    ],
)
def test_main_refuses_to_start_naming_each_missing_github_app_setting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    settings: dict[str, str],
    missing: str,
) -> None:
    import boto3  # pyright: ignore[reportMissingTypeStubs]
    import redis

    from scripts.events import factory

    runtime = tmp_path / "runtime.yaml"
    runtime.write_text(
        yaml.safe_dump(
            {
                "classes": list(CLASSES),
                "budget": {"coreMinutesPerDay": 600, "shed": {"backfill": 0.5}},
                "backfill": {"auditShare": 0.1, "moduleSweeps": False},
            }
        )
    )
    environ = {
        scheduler.contract.REDIS_URL: "redis://lab",
        scheduler.contract.RUNTIME_CONFIG: str(runtime),
        scheduler.MINIO_ENDPOINT: "endpoint",
        scheduler.MINIO_ACCESS_KEY: "access",
        scheduler.MINIO_SECRET_KEY: "secret",
        scheduler.MINIO_BUCKET: "bucket",
    } | settings
    monkeypatch.setattr(redis.Redis, "from_url", refused("Redis client"))
    monkeypatch.setattr(boto3, "client", refused("object store client"))
    monkeypatch.setattr(factory, "open_bus", refused("event bus"))
    monkeypatch.setattr(scheduler, "build", refused("scheduler"))
    monkeypatch.setattr(relay, "build", refused("relay"))

    assert scheduler.main([], environ) == 1

    assert capsys.readouterr().err == f"ci-lab scheduler refuses to start: {missing} not set\n"


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The seconds the scheduler's start slept, in order, without sleeping them."""
    slept: list[float] = []
    monkeypatch.setattr(worktrees, "time", SimpleNamespace(sleep=slept.append))
    return slept


@pytest.fixture
def start(tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch) -> Start:
    """Build the scheduler over a real repository whose n-th fetch raises the error given for n, and return it with
    the number of fetches its start made."""
    monkeypatch.setattr(scheduler, "worker_pods", lambda found: FakeKube())
    real = Mirror.fetch
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: f"file://{origin[0]}",
        shadow_report.LAB_APP: "lab-app",
    }

    def build(errors: dict[int, Exception]) -> tuple[scheduler.Scheduler, int]:
        asked: list[str] = []

        def fetch(self: Mirror, sha: str, timeout: float | None = None) -> bool:
            asked.append(sha)
            if len(asked) in errors:
                raise errors[len(asked)]
            return real(self, sha, timeout)

        monkeypatch.setattr(Mirror, "fetch", fetch)
        built = scheduler.build(environ, fake_redis(), LocalObjects(tmp_path / "objects"), Consumer([]))
        return built, len(asked)

    return build


@pytest.mark.feature("lab-scheduler-start-fetch-retry")
@pytest.mark.parametrize(
    "unanswered", [(1,), (2,), (3,), (1, 2, 3)], ids=["first", "second", "third", "three-in-a-row"]
)
def test_the_start_waits_out_a_fetch_that_times_out_and_reads_again(
    start: Start, waits: list[float], capsys: pytest.CaptureFixture[str], unanswered: tuple[int, ...]
) -> None:
    built, fetches = start({number: subprocess.TimeoutExpired(["git", "fetch"], 60.0) for number in unanswered})
    assert built.settings.trusted == frozenset({*ACTORS["actors"], ACTORS["queue_actor"]})
    assert built.settings.retries == Policy(lost=2)
    assert fetches == 3 + len(unanswered)
    assert waits == [2.0] * len(unanswered)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(unanswered)
    assert all("timed out after 60.0 seconds" in line and "file://" in line for line in lines)


@pytest.mark.feature("lab-scheduler-start-fetch-retry")
def test_the_start_ends_on_a_fetch_the_remote_refuses(start: Start, waits: list[float]) -> None:
    with pytest.raises(subprocess.CalledProcessError) as refusal:
        start({1: subprocess.CalledProcessError(128, ["git", "fetch"])})
    assert refusal.value.returncode == 128
    assert waits == []


@pytest.mark.feature("lab-scheduler-start-fetch-retry")
def test_the_first_fetch_into_an_empty_mirror_gets_five_minutes_and_a_later_one_sixty_seconds(
    start: Start, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, head = origin
    _git(repo, "branch", "later", head)
    _git(repo, "reset", "-q", "--hard", base)
    bounds: list[float | None] = []
    real = subprocess.run

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        if "fetch" in argv:
            bounds.append(options.get("timeout"))
        return real(argv, **options)

    monkeypatch.setattr(subprocess, "run", run)
    built, _ = start({})
    assert bounds == [300.0]
    assert built.ports.expander.merge_base(f"file://{repo}", head) == base
    assert bounds == [300.0, 60.0]


@pytest.fixture
def store_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str, int], tuple[list[str], list[float]]]:
    """Run the scheduler's service with a store that leaves the first refusals of one step unanswered, and return the
    steps it ran, in order, with the seconds it slept between them."""
    import boto3  # pyright: ignore[reportMissingTypeStubs]
    from redis.exceptions import TimeoutError as StoreTimeout

    from scripts.events import config, factory

    client, ran, slept = fake_redis(), list[str](), list[float]()
    clock = SimpleNamespace(sleep=slept.append, monotonic=lambda: sum(slept))
    server = SimpleNamespace(serve_forever=lambda: None)
    bus = SimpleNamespace(lab_heads=SimpleNamespace(consumer=lambda durable, subject: Consumer([])))
    ports = scheduler.Ports(Inbox(), Expander({}), lambda repo: Poster(), lambda: frozenset(), FakeKube())
    built = scheduler.Scheduler(client, LocalObjects(tmp_path / "objects"), ports, scheduler.Settings(frozenset()))
    runtime = tmp_path / "runtime.yaml"
    budget = {"coreMinutesPerDay": 600, "shed": {"backfill": 0.5}}
    backfill = {"auditShare": 0.1, "moduleSweeps": False}
    runtime.write_text(yaml.safe_dump({"classes": list(CLASSES), "budget": budget, "backfill": backfill}))
    environ = {
        scheduler.contract.RUNTIME_CONFIG: str(runtime),
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MINIO_ENDPOINT: "endpoint",
        scheduler.MINIO_ACCESS_KEY: "access",
        scheduler.MINIO_SECRET_KEY: "secret",
        scheduler.MINIO_BUCKET: "bucket",
        "CI_LAB_REDIS_GRACE_S": "12",
        scheduler.REINDEX_ON_START: "true",
    } | APP_SETTINGS

    def run(step: str, refusals: int) -> tuple[list[str], list[float]]:
        def answer(name: str, value: Any) -> Any:
            ran.append(name)
            if name == step and ran.count(name) <= refusals:
                raise StoreTimeout("nats did not answer: nats: timeout")
            return value

        monkeypatch.setattr(lab_records, "time", clock, raising=False)
        monkeypatch.setattr(lab_records, "opened", lambda found: answer("opened", client))
        monkeypatch.setattr(built.store, "reindex", lambda: answer("reindexed", 0))
        monkeypatch.setattr(scheduler.Scheduler, "index_heads", lambda self: answer("indexed", None))
        monkeypatch.setattr(scheduler.service, "serve", lambda *found: answer("bound", server))
        monkeypatch.setattr(scheduler.lease_api, "serve_control", lambda *found: server)
        monkeypatch.setattr(scheduler.metrics, "serve", lambda *found: server)
        monkeypatch.setattr(scheduler.metrics.Latest, "start", lambda self: None)
        monkeypatch.setattr(scheduler, "Thread", lambda target, daemon: SimpleNamespace(start=lambda: None))
        monkeypatch.setattr(scheduler, "build", lambda *found: built)
        monkeypatch.setattr(scheduler, "serve", lambda *found, **options: ran.append("served") or 7)
        monkeypatch.setattr(relay, "build", lambda *found: "relay")
        monkeypatch.setattr(boto3, "client", lambda name, **options: "s3 client")
        named = classmethod(lambda cls, found: config.BusConfig("nats", "nats://lab"))
        monkeypatch.setattr(config.BusConfig, "from_environ", named)
        monkeypatch.setattr(factory, "open_bus", lambda found: bus)
        assert scheduler.main([], environ) == 7
        return ran, slept

    return run


@pytest.mark.feature("lab-scheduler-start-store-retry")
@pytest.mark.parametrize(
    ("step", "ran"),
    [
        ("opened", ["opened", "opened", "opened", "reindexed", "indexed", "bound", "served"]),
        ("reindexed", ["opened", "reindexed", "reindexed", "reindexed", "indexed", "bound", "served"]),
        ("indexed", ["opened", "reindexed", "indexed", "indexed", "indexed", "bound", "served"]),
    ],
)
def test_the_start_waits_out_a_store_that_does_not_answer(
    store_start: Callable[[str, int], tuple[list[str], list[float]]],
    capsys: pytest.CaptureFixture[str],
    step: str,
    ran: list[str],
) -> None:
    assert store_start(step, 2) == (ran, [2.0, 2.0])
    lines = [line for line in capsys.readouterr().out.splitlines() if line != "reindexed 0 verdicts"]
    assert len(lines) == 2
    assert all("again in 2s" in line and "nats did not answer: nats: timeout" in line for line in lines)


@pytest.mark.feature("lab-scheduler-start-store-retry")
def test_the_start_ends_once_store_errors_outlast_the_grace_window(
    store_start: Callable[[str, int], tuple[list[str], list[float]]], capsys: pytest.CaptureFixture[str]
) -> None:
    from redis.exceptions import TimeoutError as StoreTimeout

    with pytest.raises(StoreTimeout, match="nats did not answer"):
        store_start("indexed", 100)
    assert capsys.readouterr().out.count("starting again in 2s") == 6


@pytest.mark.feature("lab-scheduler-start-store-retry")
def test_a_store_that_fails_to_open_leaves_no_bus_open(monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.exceptions import TimeoutError as StoreTimeout

    from scripts.events import factory
    from scripts.inbox import record_store

    closed: list[str] = []

    def refuse(_step: Any) -> None:
        raise StoreTimeout("nats did not answer: nats: timeout")

    monkeypatch.setattr(factory, "open_bus", lambda found: SimpleNamespace(close=lambda: closed.append("bus")))
    monkeypatch.setattr(record_store, "Answering", lambda bus, bucket: SimpleNamespace(run=refuse))
    environ = {"CI_LAB_RECORDS": "true", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://lab"}
    with pytest.raises(StoreTimeout, match="nats did not answer"):
        lab_records.opened(environ)
    assert closed == ["bus"]
