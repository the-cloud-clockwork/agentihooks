"""The dev images reach our services as one chart version, at most once in the publish window."""

import re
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
def test_the_timing_page_gives_the_publish_window_of_the_script() -> None:
    page = (ROOT / "docs/ci-timing.md").read_text()
    stated = re.findall(r"as one dev chart, at most once in (\S+) minutes", page)
    assert stated == [str(images.WINDOW // timedelta(minutes=1))]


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


@pytest.mark.feature("hives-follow-one-dev-chart")
@pytest.mark.parametrize(
    ("image", "age", "published"),
    [
        (ONE, timedelta(days=1), False),
        (TWO, timedelta(hours=2, minutes=59), False),
        (TWO, timedelta(hours=3), True),
    ],
)
def test_a_hive_batch_needs_a_new_image_and_three_hours(image: str, age: timedelta, published: bool) -> None:
    last = images.HiveBatch(OLD, ONE, NOW - age)
    assert (images.held(last, images.HiveBatch(NEW, image, NOW), images.HIVE_WINDOW) is None) is published


@pytest.mark.feature("hives-follow-one-dev-chart")
def test_a_hive_batch_takes_the_newest_green_commit_with_its_own_hive_image(monkeypatch: pytest.MonkeyPatch) -> None:
    red, no_image = "c" * 40, "d" * 40
    monkeypatch.setattr(images, "tags", {images.HIVE: {f"dev-{red}", f"dev-{NEW}", f"dev-{OLD}"}}.__getitem__)
    monkeypatch.setattr(images, "graded", lambda repository, commit: commit != red)
    history = [red, no_image, NEW, OLD]
    assert images.newest_hive("o/r", history, None) == NEW
    assert images.newest_hive("o/r", history, images.HiveBatch(NEW, ONE, NOW)) is None


@pytest.mark.feature("lab-image-tag-thirty-minutes")
def test_the_lab_takes_the_newest_image_a_green_commit_covers(monkeypatch: pytest.MonkeyPatch) -> None:
    red, green = "c" * 40, "d" * 40
    monkeypatch.setattr(images, "tags", {images.LAB: {f"dev-{commit[:7]}" for commit in (red, NEW, OLD)}}.__getitem__)
    monkeypatch.setattr(images, "graded", lambda repository, commit: commit == green)
    history = [red, green, NEW, OLD]
    assert images.newest_lab("o/r", history, None) == NEW
    assert images.newest_lab("o/r", history, images.LabMove(OLD, NOW)) == NEW
    assert images.newest_lab("o/r", history, images.LabMove(NEW, NOW)) is None
    assert images.newest_lab("o/r", [red, OLD], None) is None


@pytest.mark.feature("lab-image-tag-thirty-minutes")
@pytest.mark.parametrize(
    ("age", "moved"),
    [(timedelta(minutes=29), False), (images.WINDOW, True), (None, True)],
    ids=["held", "open", "first"],
)
def test_the_lab_tag_moves_at_most_every_thirty_minutes_and_records_its_move(
    monkeypatch: pytest.MonkeyPatch, age: timedelta | None, moved: bool
) -> None:
    asked: list[tuple[str, ...]] = []
    notes = None if age is None else {"agentihooks/commit": OLD, "agentihooks/moved-at": (NOW - age).isoformat()}
    monkeypatch.setattr(images, "tags", lambda name: {"lab", f"dev-{NEW[:7]}", f"dev-{OLD[:7]}"})
    monkeypatch.setattr(images, "_ask", lambda name, path: ({"annotations": notes}, {}))
    monkeypatch.setattr(images, "graded", lambda repository, commit: True)
    monkeypatch.setattr(images, "_history", lambda: [NEW, OLD])
    monkeypatch.setattr(images, "_run", lambda *command: asked.append(command) or "")
    images.move_lab("o/r", NOW)
    assert bool(asked) is moved
    if moved:
        [command] = asked
        image = "ghcr.io/the-cloud-clockwork/agentihooks-ci-lab-worker"
        assert command[:4] == ("docker", "buildx", "imagetools", "create")
        assert command[-3:] == ("--tag", f"{image}:lab", f"{image}:dev-{NEW[:7]}")
        written = dict(part.removeprefix("index:").split("=", 1) for part in command if part.startswith("index:"))
        monkeypatch.setattr(images, "_ask", lambda name, path: ({"annotations": written}, {}))
        assert images.last_lab_move() == images.LabMove(NEW, NOW)


@pytest.mark.feature("hives-follow-one-dev-chart")
def test_the_hive_chart_carries_its_image_and_stays_out_of_the_services_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chart = tmp_path / "chart"
    shutil.copytree(ROOT / images.SOURCE, chart)
    before = yaml.safe_load((chart / "values.yaml").read_text())
    asked: list[tuple[str, ...]] = []
    monkeypatch.setattr(images, "_run", lambda *command: asked.append(command) or "")
    batch = images.HiveBatch(NEW, ONE, NOW)
    images.package_hive(batch, chart, tmp_path)
    after = yaml.safe_load((chart / "values.yaml").read_text())
    assert before["workers"].pop("devImage") == ""
    assert after["workers"].pop("devImage") == f"dev@{ONE}"
    assert after == before
    [command] = asked
    assert command[command.index("--version") + 1] == batch.version == "0.2.0-dev.20261224120000"
    assert command[command.index("--app-version") + 1] == "dev"
    services = "0.1.0-dev.20261224130000"
    monkeypatch.setattr(images, "tags", lambda name: {"2.17.1581", services, batch.version})
    monkeypatch.setattr(images, "_run", lambda *command: (chart / "Chart.yaml").read_text())
    assert images.last_hive_batch() == batch
    assert not images.VERSION.fullmatch(batch.version)
    assert not images.HIVE_VERSION.fullmatch(services)


class _QuietDev:
    """A dev without a further push: a clock that only the follow's own pauses move, and the charts it pushes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, built_after: timedelta, green: bool, newer: bool) -> None:
        self.time = NOW
        self.built = NOW + built_after
        self.newer = newer
        self.pushed: list[tuple[str, datetime]] = []
        self.batch = images.Batch(OLD, ONE, ONE, NOW - timedelta(minutes=10))
        self.hive = images.HiveBatch(OLD, ONE, NOW - timedelta(minutes=10))
        monkeypatch.setattr(images, "short_runs", self.runs)
        monkeypatch.setattr(images, "tags", self.tags)
        monkeypatch.setattr(images, "digest", lambda name, tag: ONE if OLD[:7] in tag else TWO)
        monkeypatch.setattr(images, "graded", lambda repository, commit: green or commit == OLD)
        monkeypatch.setattr(images, "_history", lambda: [NEW, OLD])
        monkeypatch.setattr(images, "last_batch", lambda: self.batch)
        monkeypatch.setattr(images, "last_hive_batch", lambda: self.hive)
        monkeypatch.setattr(images, "_push", self.push)

    def runs(self, repository: str) -> list[dict[str, object]]:
        status = "completed" if self.time >= self.built else "in_progress"
        own = {"head_sha": NEW, "run_number": 7, "status": status}
        return [{"head_sha": "f" * 40, "run_number": 8, "status": "queued"}, own] if self.newer else [own]

    def tags(self, name: str) -> set[str]:
        commits = [OLD, NEW] if self.time >= self.built else [OLD]
        return {tag for commit in commits for tag in (f"dev-{commit[:7]}", f"dev-{commit}", f"sha-{commit}")}

    def push(self, commit: str, pack: object) -> None:
        if self.batch.commit == OLD:
            self.batch = images.Batch(commit, TWO, TWO, self.time)
            self.pushed.append(("services", self.time))
        else:
            self.hive = images.HiveBatch(commit, TWO, self.time)
            self.pushed.append(("hives", self.time))

    def pause(self, seconds: float) -> None:
        self.time += timedelta(seconds=seconds)

    def follow(self) -> None:
        images.follow("o/r", NEW, now=lambda: self.time, sleep=self.pause)


@pytest.mark.feature("dev-chart-published-on-quiet-dev")
def test_the_last_push_inside_the_waiting_time_is_published_once_without_a_further_push(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dev = _QuietDev(monkeypatch, timedelta(), green=True, newer=False)
    dev.follow()
    last = NOW - timedelta(minutes=10)
    assert dev.pushed == [("services", last + images.WINDOW), ("hives", last + images.HIVE_WINDOW)]


@pytest.mark.feature("dev-chart-published-on-quiet-dev")
@pytest.mark.parametrize("green", [True, False])
def test_the_follow_waits_for_images_being_built_and_publishes_only_a_green_commit(
    monkeypatch: pytest.MonkeyPatch, green: bool
) -> None:
    dev = _QuietDev(monkeypatch, timedelta(minutes=50), green=green, newer=False)
    dev.follow()
    assert dev.time >= dev.built
    assert [name for name, _ in dev.pushed] == (["services", "hives"] if green else [])
    if green:
        assert dev.built <= dev.pushed[0][1] <= dev.built + timedelta(minutes=5)


@pytest.mark.feature("dev-chart-published-on-quiet-dev")
def test_the_follow_leaves_the_charts_to_a_newer_push(monkeypatch: pytest.MonkeyPatch) -> None:
    dev = _QuietDev(monkeypatch, timedelta(), green=True, newer=True)
    dev.follow()
    assert (dev.pushed, dev.time) == ([], NOW)


@pytest.mark.feature("dev-chart-published-on-quiet-dev")
def test_a_failed_read_does_not_end_the_follow(monkeypatch: pytest.MonkeyPatch) -> None:
    dev = _QuietDev(monkeypatch, timedelta(), green=True, newer=False)
    failures = [OSError("the registry is unreachable")]

    def last_batch() -> images.Batch:
        if failures:
            raise failures.pop()
        return dev.batch

    monkeypatch.setattr(images, "last_batch", last_batch)
    dev.follow()
    assert [name for name, _ in dev.pushed] == ["services", "hives"]


@pytest.mark.feature("dev-chart-published-on-quiet-dev")
def test_a_failure_that_stays_turns_the_run_red_within_the_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    dev = _QuietDev(monkeypatch, timedelta(), green=True, newer=False)

    def refuse() -> images.Batch:
        raise OSError("the registry is unreachable")

    monkeypatch.setattr(images, "last_batch", refuse)
    with pytest.raises(SystemExit, match="rounds in a row failed"):
        dev.follow()
    assert timedelta(minutes=10) < dev.time - NOW < timedelta(hours=1)


@pytest.mark.feature("dev-chart-published-on-quiet-dev")
def test_an_image_that_never_comes_ends_the_follow_before_the_job_is_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    dev = _QuietDev(monkeypatch, timedelta(days=1), green=True, newer=False)
    with pytest.raises(SystemExit, match="still waits"):
        dev.follow()
    workflow = yaml.safe_load((ROOT / ".github/workflows/swarm-dev-images.yml").read_text())
    [job] = workflow["jobs"].values()
    assert dev.pushed == []
    assert images.HIVE_WINDOW < dev.time - NOW < timedelta(minutes=job["timeout-minutes"] - 10)


@pytest.mark.feature("dev-chart-published-on-quiet-dev")
def test_the_one_publisher_job_follows_a_quiet_dev_last() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/swarm-dev-images.yml").read_text())
    assert workflow["concurrency"] == {
        "group": "swarm-dev-images-${{ github.ref }}",
        "queue": "single",
        "cancel-in-progress": False,
    }
    [job] = workflow["jobs"].values()
    assert 'python -m scripts.swarm_dev_images follow --head "$GITHUB_SHA"' in job["steps"][-1]["run"]
    assert timedelta(minutes=job["timeout-minutes"]) > images.HIVE_WINDOW + timedelta(hours=1)
    assert job["permissions"]["actions"] == "read"
