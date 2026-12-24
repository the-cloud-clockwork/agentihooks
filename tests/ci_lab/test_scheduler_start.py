import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from scripts.ci_lab import relay, scheduler, shadow_report, worktrees
from scripts.ci_lab.delivery import CLASSES
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.worktrees import Mirror
from scripts.dep_manifest import _git
from tests.ci_lab.test_scheduler import ACTORS, APP_SETTINGS, Consumer, FakeKube, fake_redis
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
