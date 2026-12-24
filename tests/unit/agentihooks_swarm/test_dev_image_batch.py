"""The dev images reach our services as one chart version, at most once in thirty minutes."""

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from scripts import swarm_dev_images as images

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
OLD, NEW = "a" * 40, "b" * 40
ONE, TWO, THREE = ("sha256:" + digit * 64 for digit in "123")


def _registry(monkeypatch: pytest.MonkeyPatch, swarm: list[str], worker: list[str], green: list[str]) -> None:
    held = {
        images.SWARM: {f"dev-{commit[:7]}" for commit in swarm},
        images.WORKER: {f"sha-{commit}" for commit in worker},
    }
    monkeypatch.setattr(images, "tags", held.__getitem__)
    monkeypatch.setattr(images, "graded", lambda repository, commit: commit in green)


@pytest.mark.feature("dev-images-reach-services-as-one-batch")
@pytest.mark.parametrize(
    ("swarm", "worker", "age", "published"),
    [
        (ONE, TWO, timedelta(days=1), False),
        (THREE, TWO, timedelta(days=1), True),
        (ONE, THREE, timedelta(days=1), True),
        (THREE, TWO, timedelta(minutes=29), False),
        (THREE, TWO, images.WINDOW, True),
    ],
)
def test_a_batch_needs_a_changed_digest_and_an_open_window(
    swarm: str, worker: str, age: timedelta, published: bool
) -> None:
    last = images.Batch(OLD, ONE, TWO, NOW - age)
    assert (images.held(last, images.Batch(NEW, swarm, worker, NOW)) is None) is published
    assert images.WINDOW >= timedelta(minutes=30)


@pytest.mark.feature("dev-images-reach-services-as-one-batch")
def test_only_a_green_commit_with_both_images_is_picked(monkeypatch: pytest.MonkeyPatch) -> None:
    red, no_worker, no_swarm = "c" * 40, "d" * 40, "e" * 40
    history = [red, no_worker, no_swarm, NEW, OLD]
    _registry(monkeypatch, [red, no_worker, NEW, OLD], [red, no_swarm, NEW, OLD], [no_worker, no_swarm, NEW, OLD])
    assert images.newest_pair("o/r", history, None) == NEW
    assert images.newest_pair("o/r", history, images.Batch(NEW, ONE, TWO, NOW)) is None


@pytest.mark.feature("dev-images-reach-services-as-one-batch")
def test_every_page_of_registry_tags_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {
        "/v2/the-cloud-clockwork/agentihooks-swarm/tags/list?n=1000": (["dev-a"], {"link": '</next>; rel="next"'}),
        "/next": (["dev-b"], {}),
    }
    monkeypatch.setattr(images, "_ask", lambda name, path: ({"tags": pages[path][0]}, pages[path][1]))
    assert images.tags(images.SWARM) == {"dev-a", "dev-b"}


@pytest.mark.feature("dev-images-reach-services-as-one-batch")
def test_a_failed_registry_read_publishes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, ...]] = []

    def refuse(*asked_for: str) -> None:
        raise OSError("the registry is unreachable")

    monkeypatch.setattr(images, "_ask", refuse)
    monkeypatch.setattr(images, "_run", lambda *command: asked.append(command) or "")
    with pytest.raises(OSError, match="unreachable"):
        images.publish("o/r", NOW)
    assert asked == []


@pytest.mark.feature("dev-images-reach-services-as-one-batch")
def test_the_chart_carries_both_digests_the_commit_and_the_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chart = tmp_path / "chart"
    shutil.copytree(ROOT / images.SOURCE, chart)
    asked: list[tuple[str, ...]] = []
    monkeypatch.setattr(images, "_run", lambda *command: asked.append(command) or "")
    batch = images.Batch(NEW, ONE, TWO, NOW)
    images.package(batch, chart, tmp_path)
    values = yaml.safe_load((chart / "values.yaml").read_text())
    assert values["image"]["tag"] == f"dev@{ONE}"
    assert values["controller"]["jump"]["image"]["tag"] == f"dev@{TWO}"
    [command] = asked
    assert command[command.index("--version") + 1] == "0.1.0-dev.20261224120000"
    assert command[command.index("--app-version") + 1] == "dev"
    monkeypatch.setattr(images, "tags", lambda name: {"2.17.1581", "0.1.0-dev.20261224110000", batch.version})
    monkeypatch.setattr(images, "_run", lambda *command: (chart / "Chart.yaml").read_text())
    assert images.last_batch() == batch


@pytest.mark.feature("dev-images-reach-services-as-one-batch")
def test_the_release_chart_names_the_release_images(tmp_path: Path) -> None:
    shutil.copytree(ROOT / images.SOURCE, tmp_path / "chart")
    images.write_tags(tmp_path / "chart", "2.17.1581", "2.17.1581")
    before = yaml.safe_load((ROOT / images.SOURCE / "values.yaml").read_text())
    after = yaml.safe_load((tmp_path / "chart/values.yaml").read_text())
    assert after["image"].pop("tag") == after["controller"]["jump"]["image"].pop("tag") == "2.17.1581"
    del before["image"]["tag"], before["controller"]["jump"]["image"]["tag"]
    assert after == before
    with pytest.raises(SystemExit):
        images.write_tags(tmp_path / "chart", "2.17.1581", "2.17.1581")
