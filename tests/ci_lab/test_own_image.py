"""The lab scheduler names the image it runs in its capacity document, read once from its own pod."""

from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.ci_lab import capacity, pods, scheduler
from scripts.ci_lab.capacity import Load
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_pods import Opener, kube, pod_body
from tests.ci_lab.test_scheduler import Consumer, FakeChecks, Run, fake_redis
from tests.ci_lab.test_scheduler import lab as lab

NAME = "ghcr.io/org/swarm"
OLD, OTHER = f"sha256:{'a' * 64}", f"sha256:{'b' * 64}"


@pytest.mark.feature("lab-build-behind")
@pytest.mark.parametrize(
    ("declared", "named"),
    [(f"{NAME}@{OLD}", f"{NAME}@{OLD}"), (f"{NAME}:dev", f"{NAME}:dev@{OTHER}")],
    ids=["pinned", "tag"],
)
def test_the_own_image_carries_the_declared_digest_else_the_running_one_and_is_read_once(
    tmp_path: Path, declared: str, named: str
) -> None:
    opener = Opener(body=pod_body(declared, f"{NAME}@{OTHER}"))
    own = pods.OwnImage(kube(tmp_path, opener).images, "ci-lab-scheduler-1")
    assert [own(), own()] == [named, named]
    [(request, _)] = opener.calls
    assert request.full_url.endswith("/pods/ci-lab-scheduler-1")


@pytest.mark.feature("lab-build-behind")
def test_an_unread_own_image_is_empty_and_read_again_after_a_minute(tmp_path: Path) -> None:
    opener = Opener(OSError("refused"), pod_body(f"{NAME}@{OLD}", f"{NAME}@{OLD}"))
    now = [5.0]
    own = pods.OwnImage(kube(tmp_path, opener).images, "ci-lab-scheduler-1", lambda: now[0])
    assert own() == ""
    opener.error = None
    now[0] = 64.9
    assert own() == ""
    assert len(opener.calls) == 1
    now[0] = 65.0
    assert own() == f"{NAME}@{OLD}"


@pytest.mark.feature("lab-build-behind")
def test_no_pod_is_read_without_a_pod_name() -> None:
    def refuse(pod: str) -> pods.Images | None:
        pytest.fail(f"read {pod!r}")

    assert pods.OwnImage(refuse, "")() == ""


@pytest.mark.feature("lab-build-behind")
def test_the_document_names_the_image_of_the_load_and_no_image_when_it_is_unknown(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({})
    assert "image" not in capacity.document(run.engine.load(1000))
    monkeypatch.setattr(run.engine, "image", lambda: f"{NAME}@{OLD}")
    assert capacity.document(run.engine.load(1000))["image"] == f"{NAME}@{OLD}"
    assert "image" not in capacity.document(Load({}, {}, slots_total=0, slots_busy=0))


@pytest.mark.feature("lab-build-behind")
def test_build_reads_the_image_of_the_pod_its_host_name_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({repo}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    monkeypatch.setattr(scheduler, "Checks", FakeChecks)
    opener = Opener(body=pod_body(f"{NAME}@{OLD}", f"{NAME}@{OLD}"))
    monkeypatch.setattr(scheduler, "worker_pods", lambda environ: kube(tmp_path, opener))
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: "repository",
        "HOSTNAME": "ci-lab-scheduler-1",
    }
    built = scheduler.build(environ, fake_redis(), LocalObjects(tmp_path / "objects"), Consumer([]))
    assert built.image() == f"{NAME}@{OLD}"
    assert opener.calls[0][0].full_url.endswith("/pods/ci-lab-scheduler-1")


@pytest.mark.feature("lab-build-behind")
def test_a_scheduler_built_without_ports_builds_its_load() -> None:
    engine = scheduler.Scheduler(fake_redis(), None, None, None)  # pyright: ignore[reportArgumentType]
    assert engine.load(1000).image == ""
