"""Scheduler main wires the lease API's stale-restart seam with the wanted image and the pods port reader, and its shed
port with the daily core budget; scheduler build wires the expander with the same image, read once per expansion. Kept
out of tests/ci_lab/test_scheduler.py, which is at the file-lines cap."""

import ssl
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest
import yaml

from scripts.ci_lab import mutation_build, pods, relay, scheduler
from scripts.ci_lab.delivery import CLASSES
from scripts.ci_lab.digests import StaticInputs, Toolchain, static_key
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.leases import Leases
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.static_gates import StaticGate
from scripts.ci_lab.units import Priority, Unit
from scripts.dep_manifest import _git
from tests.ci_lab.test_scheduler import (
    ACTOR,
    APP_SETTINGS,
    HEAD_A,
    LOCK,
    Consumer,
    Expander,
    Inbox,
    Poster,
    RelayBuilds,
    _blob,
    _gate,
    _no_tests,
    fake_redis,
    unit,
)
from tests.ci_lab.test_scheduler import origin as origin

DAY_MS = 1_795_700_000_000
RUNNING = "ghcr.io/lab-worker@sha256:running"
RELEASED = "ghcr.io/lab-worker@sha256:released"


class Served(NamedTuple):
    leases: Leases


def run_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, managed: pods.Pods, image: str = "", file: Path | None = None
) -> Served:
    """Run scheduler main with build and listen faked and return the leases it serves."""
    import boto3  # pyright: ignore[reportMissingTypeStubs]
    import redis

    from scripts.events import config, factory

    client = fake_redis()
    served: list[Leases] = []
    bus = SimpleNamespace(lab_heads=SimpleNamespace(consumer=lambda durable, subject: "consumer"))

    def build(environ: Any, redis_client: Any, objects: Any, consumer: Any) -> scheduler.Scheduler:
        ports = scheduler.Ports(Inbox(), Expander({}), lambda repo: Poster(), frozenset[str], managed)
        return scheduler.Scheduler(redis_client, objects, ports, scheduler.Settings(frozenset()))

    def listen(found: Any, leases: Leases, *rest: Any) -> list[Any]:
        served.append(leases)
        return []

    runtime = tmp_path / "runtime.yaml"
    runtime.write_text(
        yaml.safe_dump(
            {
                "classes": list(CLASSES),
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
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
    }
    if image:
        environ[scheduler.IMAGE] = image
    if file is not None:
        environ["CI_LAB_IMAGE_FILE"] = str(file)
    bound = config.BusConfig(backend="nats", url="nats://lab", provision=False)
    monkeypatch.setattr(redis.Redis, "from_url", lambda url, **options: client)
    monkeypatch.setattr(boto3, "client", lambda name, **options: "s3 client")
    monkeypatch.setattr(
        config.BusConfig, "from_environ", classmethod(lambda cls, found: config.BusConfig("nats", "nats://lab"))
    )
    monkeypatch.setattr(factory, "open_bus", lambda found: bus if found == bound else None)
    monkeypatch.setattr(scheduler, "_now_ms", lambda: DAY_MS)
    monkeypatch.setattr(scheduler, "build", build)
    monkeypatch.setattr(scheduler, "listen", listen)
    monkeypatch.setattr(scheduler, "serve", lambda *args, **options: 7)
    monkeypatch.setattr(relay, "build", RelayBuilds())

    assert scheduler.main([], environ | APP_SETTINGS) == 7
    return Served(served[0])


@pytest.mark.feature("lab-worker-seat-keeping-restart")
def test_main_builds_leases_with_the_wanted_image_and_the_pods_port_image_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = pods.KubePods("https://api:6443", "ci-lab", tmp_path / "token", ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))

    leases = run_main(tmp_path, monkeypatch, kube, "ghcr.io/lab-worker@sha256:wanted").leases

    assert leases.image() == "ghcr.io/lab-worker@sha256:wanted"
    assert leases.images == kube.images


@pytest.mark.feature("lab-worker-seat-keeping-restart")
def test_main_gives_leases_the_unmanaged_image_reader_outside_a_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leases = run_main(tmp_path, monkeypatch, pods.unmanaged).leases

    assert leases.image() == ""
    assert leases.images is pods.unread


@pytest.mark.feature("lab-worker-image-read-live")
def test_a_running_scheduler_answers_stale_from_the_rewritten_image_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "image"
    file.write_text(f"{RUNNING}\n")
    leases = run_main(tmp_path, monkeypatch, pods.unmanaged, RELEASED, file).leases
    leases.images = lambda worker: pods.Images("ghcr.io/lab-worker:dev", RUNNING)

    assert leases.stale("worker") is False
    file.write_text(f"{RELEASED}\n")
    assert leases.stale("worker") is True
    file.unlink()
    assert leases.stale("worker") is True


def _static(repo: Path, base: str, head: str, image: str) -> tuple[Unit, ...]:
    """The units of the two gates `_expander` finds, keyed on one worker image."""
    locks = _blob(repo, head, LOCK), _blob(repo, head, "pyproject.toml")
    chain = Toolchain(sys.version.split()[0], {}, *locks, image, {})
    files = {"src/a.py": _blob(repo, head, "src/a.py")}
    return tuple(
        Unit("static", static_key(StaticInputs(name, files, {}, base, chain)), (name,)) for name in ("size", "format")
    )


def _expander(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Mapping[str, str]) -> scheduler.MirrorExpander:
    """The expander scheduler build wires from the environment, over two static gates and no dependency manifest."""

    def discover(workflow: str, registry: object, reusable: object) -> list[StaticGate]:
        return [_gate(name, "lint", ("src",), ()) for name in ("size", "format")]

    monkeypatch.setattr(scheduler, "discover", discover)
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({repo}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    _git(tmp_path, "init", "-q", "--bare", str(tmp_path / "node"))
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: "repository",
        **settings,
    }
    built = scheduler.build(environ, fake_redis(), LocalObjects(tmp_path / "objects"), Consumer([]))
    expander = built.ports.expander
    assert isinstance(expander, scheduler.MirrorExpander)
    expander.manifests = _no_tests
    assert expander.builds.beside
    assert built.builds is expander.builds
    expander.builds = mutation_build.Builds()
    return expander


@pytest.mark.feature("lab-worker-image-read-live")
def test_the_next_expansion_is_keyed_on_the_rewritten_image_file_with_no_rebuild(
    tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, head = origin
    file = tmp_path / "image"
    file.write_text(f"{RUNNING}\n")
    expander = _expander(tmp_path, monkeypatch, {scheduler.IMAGE: "unread", "CI_LAB_IMAGE_FILE": str(file)})
    request = GradeRequest(f"file://{repo}", head, base, Priority.PULL_REQUEST, ACTOR, False)

    assert expander.expand(request).gates["lint"] == _static(repo, base, head, RUNNING)
    file.write_text(f"{RELEASED}\n")
    assert expander.expand(request).gates["lint"] == _static(repo, base, head, RELEASED)
    file.unlink()
    assert expander.expand(request).gates["lint"] == _static(repo, base, head, RELEASED)


@pytest.mark.feature("lab-worker-image-read-live")
def test_one_expansion_reads_the_wanted_image_once(
    tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, head = origin
    expander = _expander(tmp_path, monkeypatch, {})
    images = iter([RUNNING, RELEASED])
    expander.image = lambda: next(images)
    request = GradeRequest(f"file://{repo}", head, base, Priority.PULL_REQUEST, ACTOR, False)

    assert expander.expand(request).gates["lint"] == _static(repo, base, head, RUNNING)
    assert expander.expand(request).gates["lint"] == _static(repo, base, head, RELEASED)


@pytest.mark.feature("lab-worker-image-read-live")
def test_the_leases_keep_the_image_the_expander_read_before_the_file_went(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "image"
    file.write_text(RELEASED)
    expander = _expander(tmp_path, monkeypatch, {scheduler.IMAGE: RUNNING, "CI_LAB_IMAGE_FILE": str(file)})
    assert expander.image() == RELEASED
    file.unlink()

    leases = run_main(tmp_path, monkeypatch, pods.unmanaged, RUNNING, file).leases

    assert leases.image() == expander.image() == RELEASED


@pytest.mark.feature("lab-worker-image-read-live")
@pytest.mark.parametrize(("settings", "image"), [({scheduler.IMAGE: RUNNING}, RUNNING), ({}, "")])
def test_with_no_image_file_the_keys_are_those_of_the_image_setting(
    tmp_path: Path,
    origin: tuple[Path, str, str],
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, str],
    image: str,
) -> None:
    repo, base, head = origin
    expander = _expander(tmp_path, monkeypatch, settings)
    request = GradeRequest(f"file://{repo}", head, base, Priority.PULL_REQUEST, ACTOR, False)

    assert expander.expand(request).gates["lint"] == _static(repo, base, head, image)


@pytest.mark.feature("lab-slot-admission")
@pytest.mark.parametrize("cls", ["promotion", "backfill"])
def test_main_leases_work_after_the_legacy_daily_budget_was_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cls: str
) -> None:
    leases = run_main(tmp_path, monkeypatch, pods.unmanaged).leases
    legacy = "agentihooks-ci:budget:" + time.strftime("%Y-%m-%d", time.gmtime(DAY_MS / 1000))
    leases.queue.client.set(legacy, "1000000", ex=172800)
    checked = unit(1)
    leases.queue.enqueue([checked], HEAD_A, {}, rank=CLASSES.index(cls))
    (grant,) = leases.lease("worker", 1, frozenset(), 0)
    assert grant.unit == checked
    assert grant.slots == 1
    assert leases.queue.client.get(legacy) == "1000000"
