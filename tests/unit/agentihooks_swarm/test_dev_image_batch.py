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
OLD, NEW, MIDDLE = "a" * 40, "b" * 40, "c" * 40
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


class _HiveCharts:
    """The published hive charts of a dev whose newest commit is NEW, and the ones a run adds."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, last: images.HiveBatch | None) -> None:
        self.last = last
        self.red: set[str] = set()
        self.built = {NEW, MIDDLE, OLD}
        self.pushed: list[images.HiveBatch] = []
        monkeypatch.setattr(images, "_history", lambda: [NEW, MIDDLE, OLD])
        monkeypatch.setattr(images, "tags", lambda name: {f"dev-{commit}" for commit in self.built})
        monkeypatch.setattr(images, "digest", lambda name, tag: f"sha256:{tag.removeprefix('dev-')}")
        monkeypatch.setattr(images, "graded", lambda repository, commit: commit not in self.red)
        monkeypatch.setattr(images, "last_hive_batch", lambda: self.last)
        monkeypatch.setattr(images, "package_hive", self.package)
        monkeypatch.setattr(images, "_push", lambda commit, pack: pack(Path(), Path()))

    def package(self, batch: images.HiveBatch, chart: Path, destination: Path) -> Path:
        self.pushed.append(batch)
        self.last = batch
        return destination


@pytest.mark.feature("hive-chart-asked-for-by-hand")
@pytest.mark.parametrize(("asked", "published"), [([], []), (["--commit", MIDDLE], [MIDDLE])], ids=["timed", "by-hand"])
def test_inside_the_three_hours_only_a_commit_asked_for_by_hand_is_published(
    monkeypatch: pytest.MonkeyPatch, asked: list[str], published: list[str]
) -> None:
    charts = _HiveCharts(monkeypatch, images.HiveBatch(OLD, ONE, datetime.now(UTC) - timedelta(hours=1)))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert images.main(["publish-hive", *asked]) == 0
    assert [batch.commit for batch in charts.pushed] == published


@pytest.mark.feature("hive-chart-asked-for-by-hand")
@pytest.mark.parametrize(
    ("commit", "red", "built", "last", "reason"),
    [
        (NEW, {NEW}, {NEW, OLD}, OLD, "no green short set"),
        (NEW, set(), {OLD}, OLD, "no hive image"),
        (NEW[:7], set(), {NEW, OLD}, OLD, "no commit of dev after"),
        ("", set(), {NEW, OLD}, OLD, "no commit of dev after"),
        (MIDDLE, set(), {NEW, MIDDLE}, MIDDLE, "no commit of dev after"),
        (OLD, set(), {NEW, OLD}, MIDDLE, "no commit of dev after"),
        (NEW, set(), {NEW}, "d" * 40, "no commit of dev after"),
    ],
    ids=["red", "no-image", "short-name", "empty", "published", "older", "last-out-of-sight"],
)
def test_a_commit_asked_for_by_hand_is_refused_unless_it_is_green_built_and_new(
    monkeypatch: pytest.MonkeyPatch, commit: str, red: set[str], built: set[str], last: str, reason: str
) -> None:
    charts = _HiveCharts(monkeypatch, images.HiveBatch(last, ONE, NOW - timedelta(days=1)))
    charts.red, charts.built = red, built
    with pytest.raises(SystemExit, match=reason):
        images.publish_asked_hive("o/r", commit, NOW)
    assert charts.pushed == []


@pytest.mark.feature("hive-chart-asked-for-by-hand")
def test_an_image_asked_for_by_hand_that_the_last_chart_carries_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    charts = _HiveCharts(monkeypatch, images.HiveBatch(OLD, f"sha256:{NEW}", NOW - timedelta(hours=1)))
    with pytest.raises(SystemExit, match="it carries the digests of"):
        images.publish_asked_hive("o/r", NEW, NOW)
    assert charts.pushed == []


@pytest.mark.feature("hive-chart-asked-for-by-hand")
def test_the_first_hive_chart_can_be_asked_for_by_hand(monkeypatch: pytest.MonkeyPatch) -> None:
    charts = _HiveCharts(monkeypatch, None)
    images.publish_asked_hive("o/r", NEW, NOW)
    assert charts.pushed == [images.HiveBatch(NEW, f"sha256:{NEW}", NOW)]


@pytest.mark.feature("hive-chart-asked-for-by-hand")
def test_a_chart_asked_for_by_hand_does_not_move_the_timed_pace(monkeypatch: pytest.MonkeyPatch) -> None:
    timed = NOW - timedelta(hours=2)
    charts = _HiveCharts(monkeypatch, images.HiveBatch(OLD, ONE, timed))
    images.publish_asked_hive("o/r", MIDDLE, NOW)
    due = timed + images.HIVE_WINDOW
    assert images.publish_hive("o/r", due - timedelta(seconds=1)).due == due
    assert images.publish_hive("o/r", due).due is None
    assert [(batch.commit, batch.time) for batch in charts.pushed] == [(MIDDLE, NOW), (NEW, due)]
    assert charts.pushed[1].paced == due


@pytest.mark.feature("hive-chart-asked-for-by-hand")
def test_a_chart_published_beside_the_run_is_not_published_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    before = images.HiveBatch(OLD, ONE, NOW - timedelta(days=1))
    other = images.HiveBatch(NEW, f"sha256:{NEW}", NOW)
    charts = _HiveCharts(monkeypatch, before)
    reads = [before, other, before, other]
    monkeypatch.setattr(images, "last_hive_batch", lambda: reads.pop(0))
    assert images.publish_hive("o/r", NOW).due == NOW + images.PAUSE
    with pytest.raises(SystemExit, match="another run published"):
        images.publish_asked_hive("o/r", NEW, NOW)
    assert charts.pushed == []


@pytest.mark.feature("hive-chart-asked-for-by-hand")
def test_the_chart_asked_for_by_hand_says_when_the_timed_pace_began(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chart = tmp_path / "chart"
    shutil.copytree(ROOT / images.SOURCE, chart)
    monkeypatch.setattr(images, "_run", lambda *command: "")
    batch = images.HiveBatch(NEW, ONE, NOW, NOW - timedelta(hours=1))
    images.package_hive(batch, chart, tmp_path)
    monkeypatch.setattr(images, "tags", lambda name: {batch.version})
    monkeypatch.setattr(images, "_run", lambda *command: (chart / "Chart.yaml").read_text())
    assert images.last_hive_batch() == batch
    assert batch.paced == NOW - timedelta(hours=1)


@pytest.mark.feature("hive-chart-asked-for-by-hand")
def test_a_hand_dispatch_runs_on_dev_alone_and_only_publishes_the_named_hive_chart() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/swarm-dev-images.yml").read_text())
    assert workflow[True]["push"] == {"branches": ["dev"]}
    [(name, asked)] = workflow[True]["workflow_dispatch"]["inputs"].items()
    assert (name, asked["required"], asked["type"]) == ("commit", True, "string")
    [job] = workflow["jobs"].values()
    assert job["if"] == "github.event_name == 'push' || github.ref == 'refs/heads/dev'"
    runs = {step["run"].split("python -m ", 1)[1].strip(): step for step in job["steps"] if "run" in step}
    by_hand = 'scripts.swarm_dev_images publish-hive --commit "$COMMIT"'
    assert by_hand in runs
    for command, step in runs.items():
        event = "workflow_dispatch" if command == by_hand else "push"
        assert f"github.event_name == '{event}'" in step["if"], command
    assert runs[by_hand]["env"]["COMMIT"] == "${{ inputs.commit }}"
    assert "inputs." not in runs[by_hand]["run"]


class _LabRegistry:
    """The two image repositories the CI lab follows, with the notes of their lab tags, and the git reads of a move."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, history: list[str], workers: list[str]) -> None:
        self.history = history
        self.built = {images.SWARM: set(history), images.LAB: set(workers)}
        self.red: set[str] = set()
        self.repairs: list[str] = []
        self.changed: set[tuple[str, str]] = set()
        self.notes: dict[str, dict[str, str]] = {}
        self.moved: list[tuple[str, str]] = []
        monkeypatch.setattr(images, "tags", self.tags)
        monkeypatch.setattr(images, "graded", lambda repository, commit: commit not in self.red)
        monkeypatch.setattr(images, "_ask", lambda name, path: ({"annotations": self.notes[name]}, {}))
        monkeypatch.setattr(images, "_history", lambda: self.history)
        monkeypatch.setattr(images, "_run", self.run)

    def tags(self, name: str) -> set[str]:
        return {f"dev-{commit[:7]}" for commit in self.built[name]} | ({"lab"} if name in self.notes else set())

    def run(self, *command: str) -> str:
        if command[:2] == ("git", "log"):
            assert "--grep=^Lab-Repair: now$" in command
            return "\n".join(self.repairs)
        if command[:2] == ("git", "diff"):
            pair = next(part for part in command if ".." in part).split("..")
            return "scripts/ci_lab/x.py\n" if tuple(pair) in self.changed else ""
        assert command[:4] == ("docker", "buildx", "imagetools", "create")
        written = dict(part.removeprefix("index:").split("=", 1) for part in command if part.startswith("index:"))
        name = command[-1].split(":")[0].rsplit("/", 1)[1]
        assert command[-3:-1] == ("--tag", f"ghcr.io/the-cloud-clockwork/{name}:lab")
        self.notes[name] = written
        self.moved.append((name, command[-1].rsplit(":dev-", 1)[1]))
        return ""

    def at(self, commit: str, worker: str, age: timedelta) -> None:
        self.notes[images.LAB] = {"agentihooks/commit": worker}
        self.notes[images.SWARM] = {"agentihooks/commit": commit, "agentihooks/moved-at": (NOW - age).isoformat()}


@pytest.mark.feature("lab-image-tag-thirty-minutes")
def test_the_lab_takes_a_green_commit_whose_worker_image_holds_its_lab_code(monkeypatch: pytest.MonkeyPatch) -> None:
    red, unbuilt, green, worker = "c" * 40, "d" * 40, "e" * 40, "f" * 40
    lab = _LabRegistry(monkeypatch, [red, unbuilt, green, worker, OLD], [red, worker, OLD])
    lab.red = {red}
    lab.changed = {(worker, unbuilt)}
    assert images.newest_lab("o/r", lab.history, None) == (green, worker)
    assert images.newest_lab("o/r", lab.history, images.LabMove(OLD, NOW)) == (green, worker)
    assert images.newest_lab("o/r", lab.history, images.LabMove(green, NOW)) is None
    lab.built[images.SWARM].discard(green)
    assert images.newest_lab("o/r", lab.history, None) == (worker, worker)


@pytest.mark.feature("lab-image-tag-thirty-minutes")
def test_the_lab_takes_no_commit_when_none_of_the_history_is_green(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = _LabRegistry(monkeypatch, [NEW, OLD], [NEW, OLD])
    lab.red = {NEW, OLD}
    assert images.newest_lab("o/r", lab.history, None) is None


@pytest.mark.feature("lab-image-tag-thirty-minutes")
@pytest.mark.parametrize(
    ("age", "moved"),
    [(timedelta(hours=2, minutes=59), False), (timedelta(hours=3), True), (None, True)],
    ids=["held", "open", "first"],
)
def test_the_scheduler_and_worker_tags_move_together_at_most_every_three_hours(
    monkeypatch: pytest.MonkeyPatch, age: timedelta | None, moved: bool
) -> None:
    lab = _LabRegistry(monkeypatch, [NEW, OLD], [NEW, OLD])
    if age is not None:
        lab.at(OLD, OLD, age)
    outcome = images.move_lab("o/r", NOW)
    assert lab.moved == ([(images.LAB, NEW[:7]), (images.SWARM, NEW[:7])] if moved else [])
    assert outcome.due == (None if moved or age is None else NOW - age + timedelta(hours=3))
    if moved:
        assert images.last_lab_move() == images.LabMove(NEW, NOW)
        assert images.move_lab("o/r", NOW + timedelta(days=1)).due is None
        assert len(lab.moved) == 2


@pytest.mark.feature("lab-image-tag-thirty-minutes")
def test_a_worker_image_that_did_not_change_keeps_its_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = _LabRegistry(monkeypatch, [NEW, OLD], [OLD])
    lab.at(OLD, OLD, timedelta(days=1))
    images.move_lab("o/r", NOW)
    assert lab.moved == [(images.SWARM, NEW[:7])]


@pytest.mark.feature("lab-image-tag-thirty-minutes")
def test_a_move_cut_between_the_two_tags_is_finished_by_the_next_round(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = _LabRegistry(monkeypatch, [NEW, OLD], [NEW, OLD])
    lab.at(OLD, OLD, timedelta(days=1))
    lab.notes[images.LAB] = {"agentihooks/commit": NEW}
    images.move_lab("o/r", NOW)
    assert lab.moved == [(images.SWARM, NEW[:7])]


@pytest.mark.feature("lab-image-tag-thirty-minutes")
def test_a_repair_line_moves_the_lab_at_once_and_only_to_images_that_hold_it(monkeypatch: pytest.MonkeyPatch) -> None:
    other = "c" * 40
    lab = _LabRegistry(monkeypatch, [NEW, other, OLD], [other, OLD])
    lab.at(OLD, OLD, timedelta(minutes=5))
    lab.repairs = [NEW]
    lab.changed = {(other, NEW)}
    waiting = images.move_lab("o/r", NOW)
    assert (lab.moved, waiting.due) == ([], NOW + images.PAUSE)
    lab.built[images.LAB].add(NEW)
    images.move_lab("o/r", NOW)
    assert lab.moved == [(images.LAB, NEW[:7]), (images.SWARM, NEW[:7])]
    lab.history = ["d" * 40, *lab.history]
    lab.built[images.SWARM].add("d" * 40)
    assert images.move_lab("o/r", NOW + timedelta(minutes=5)).due == NOW + timedelta(hours=3)
    assert len(lab.moved) == 2


@pytest.mark.feature("lab-image-tag-thirty-minutes")
@pytest.mark.parametrize(("older_pair", "due"), [(False, None), (True, NOW + timedelta(hours=2, minutes=55))])
def test_a_red_repair_neither_moves_the_lab_nor_keeps_the_publisher_waiting(
    monkeypatch: pytest.MonkeyPatch, older_pair: bool, due: datetime | None
) -> None:
    history = [NEW, "c" * 40, OLD] if older_pair else [NEW, OLD]
    lab = _LabRegistry(monkeypatch, history, history)
    lab.at(OLD, OLD, timedelta(minutes=5))
    lab.repairs, lab.red = [NEW], {NEW}
    assert images.move_lab("o/r", NOW).due == due
    assert lab.moved == []


@pytest.mark.feature("lab-image-tag-thirty-minutes")
def test_the_lab_inputs_are_the_paths_that_build_a_worker_image() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci-lab-image.yml").read_text())
    assert list(images.LAB_INPUTS) == workflow[True]["push"]["paths"]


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
        monkeypatch.setattr(images, "move_lab", lambda repository, now: images.Outcome("Lab kept"))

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
def test_the_follow_moves_a_held_lab_when_its_waiting_time_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    dev = _QuietDev(monkeypatch, timedelta(), green=True, newer=False)
    due = NOW + timedelta(hours=4)
    moved: list[datetime] = []

    def move(repository: str, now: datetime) -> images.Outcome:
        if now < due:
            return images.Outcome("Lab kept", due)
        moved.append(now)
        return images.Outcome("Lab moved")

    monkeypatch.setattr(images, "move_lab", move)
    dev.follow()
    assert moved == [due]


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
    pushed = "${{ github.event_name == 'push' && github.ref == 'refs/heads/dev' && "
    assert workflow["concurrency"]["group"].startswith(f"{pushed}format('swarm-dev-images-{{0}}', github.ref) || ")
    assert workflow["concurrency"]["queue"] == f"{pushed}'single' || 'max' }}}}"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    [job] = workflow["jobs"].values()
    assert 'python -m scripts.swarm_dev_images follow --head "$GITHUB_SHA"' in job["steps"][-1]["run"]
    assert timedelta(minutes=job["timeout-minutes"]) > images.HIVE_WINDOW + timedelta(hours=1)
    assert job["permissions"]["actions"] == "read"
