"""The CI platform charts reach the registry from a green dev commit and from each release, and from nowhere else."""

import re
import subprocess
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_chart_publish as charts
from scripts.ci_branch_lanes import problems

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/ci-charts.yml"
NOW = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
PUSHED, CUT, GREEN, OLDER = "a" * 40, "b" * 40, "c" * 40, "d" * 40


class Registry:
    """A commit with one chart, a git and helm that only keep a log, and the packed files they leave."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[list[str]] = []
        self.metadata: dict[str, Any] = {}
        self.broken = ""
        self.source = folder / "source"
        for name in ("agentihooks-ci-one", "agentihooks-ci-two", "agentihooks-swarm"):
            chart = self.source / charts.SOURCE / name
            (chart / "examples").mkdir(parents=True)
            (chart / "Chart.yaml").write_text(f"apiVersion: v2\nname: {name}\nversion: 0.1.0\n")
            (chart / "examples/small.yaml").write_text("a: 1\n")
        monkeypatch.setattr(charts, "_run", self.run)

    def run(self, *command: str, cwd: Path | None = None) -> None:
        self.calls.append(list(command))
        if command[0] == "sha256sum":
            subprocess.run(command, cwd=cwd, check=True, capture_output=True)
        elif command[:2] == ("git", "archive"):
            subprocess.run(["tar", "-cf", command[3], "-C", str(self.source), charts.SOURCE], check=True)
        elif command[0] == "tar":
            subprocess.run(command, check=True)
        elif command[:2] == ("helm", "package"):
            chart, destination = Path(command[2]), Path(command[-1])
            self.metadata[chart.name] = yaml.safe_load((chart / "Chart.yaml").read_text())
            destination.mkdir()
            (destination / f"{chart.name}-{command[4]}.tgz").touch()
        elif command[:2] == ("helm", "template") and self.broken and self.broken in command[3]:
            raise subprocess.CalledProcessError(1, command)

    def pushed(self) -> list[str]:
        return [Path(call[2]).name for call in self.calls if call[:2] == ["helm", "push"]]


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Registry:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    return Registry(tmp_path, monkeypatch)


def dev(monkeypatch: pytest.MonkeyPatch, heads: list[str], green: set[str]) -> None:
    monkeypatch.setattr(charts, "short_runs", lambda repository: [{"head_sha": head} for head in heads])
    monkeypatch.setattr(charts, "contains", lambda head, commit: head != OLDER)
    monkeypatch.setattr(charts, "graded", lambda repository, commit: commit in green)


@pytest.mark.feature("ci-charts-published-from-green-dev-and-releases")
def test_a_release_publishes_every_ci_chart_of_its_commit_under_its_number(
    registry: Registry, capsys: pytest.CaptureFixture[str]
) -> None:
    assert charts.main(["--commit", PUSHED, "--release", "v2.18.3"]) == 0
    assert registry.pushed() == ["agentihooks-ci-one-2.18.3.tgz", "agentihooks-ci-two-2.18.3.tgz"]
    assert {call[3] for call in registry.calls if call[:2] == ["helm", "push"]} == {
        "oci://ghcr.io/the-cloud-clockwork/charts"
    }
    package = next(call for call in registry.calls if call[:2] == ["helm", "package"])
    assert package[3:7] == ["--version", "2.18.3", "--app-version", "2.18.3"]
    assert registry.calls[0][-2:] == [PUSHED, charts.SOURCE]
    assert registry.metadata["agentihooks-ci-one"]["annotations"] == {"agentihooks/commit": PUSHED}
    assert PUSHED in capsys.readouterr().out


@pytest.mark.feature("ci-charts-published-from-green-dev-and-releases")
def test_a_push_publishes_a_dev_version_from_the_newest_green_commit_that_holds_it(
    registry: Registry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dev(monkeypatch, [CUT, GREEN, PUSHED, OLDER], {GREEN, PUSHED, OLDER})
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert charts.main(["--commit", PUSHED]) == 0
    assert registry.calls[0][:2] == ["git", "fetch"]
    archive = next(call for call in registry.calls if call[:2] == ["git", "archive"])
    assert archive[-2] == GREEN
    names = registry.pushed()
    assert [re.sub(r"\d{14}", "TIME", name) for name in names] == [
        "agentihooks-ci-one-0.1.0-dev.TIME.tgz",
        "agentihooks-ci-two-0.1.0-dev.TIME.tgz",
    ]
    package = next(call for call in registry.calls if call[:2] == ["helm", "package"])
    assert package[5:7] == ["--app-version", "dev"]
    assert all(name in summary.read_text() for name in names)


@pytest.mark.feature("ci-charts-published-from-green-dev-and-releases")
def test_a_chart_whose_example_does_not_render_stops_every_push(registry: Registry) -> None:
    registry.broken = "agentihooks-ci-two"
    with pytest.raises(subprocess.CalledProcessError):
        charts.main(["--commit", PUSHED, "--release", "v2.18.3"])
    assert registry.pushed() == []


@pytest.mark.feature("ci-charts-published-from-green-dev-and-releases")
def test_a_chart_that_brings_a_changed_archive_along_stops_every_push(registry: Registry) -> None:
    chart = registry.source / charts.SOURCE / "agentihooks-ci-two"
    (chart / "charts").mkdir()
    (chart / "charts/other-1.0.0.tgz").write_text("as recorded")
    digest = sha256(b"as recorded").hexdigest()
    (chart / charts.CHECKSUMS).write_text(f"{digest}  charts/other-1.0.0.tgz\n")
    assert charts.main(["--commit", PUSHED, "--release", "v2.18.3"]) == 0
    assert len(registry.pushed()) == 2
    registry.calls.clear()
    (chart / "charts/other-1.0.0.tgz").write_text("changed")
    with pytest.raises(subprocess.CalledProcessError):
        charts.main(["--commit", PUSHED, "--release", "v2.18.4"])
    assert registry.pushed() == []


@pytest.mark.feature("ci-charts-published-from-green-dev-and-releases")
def test_a_push_waits_for_a_green_commit_and_gives_up_at_the_limit(
    registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    green: set[str] = {OLDER}
    dev(monkeypatch, [CUT, PUSHED, OLDER], green)
    clock = [NOW]

    def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)
        if clock[0] == NOW + 2 * charts.PAUSE:
            green.add(CUT)

    assert charts.wait_for_green("o/r", PUSHED, lambda: clock[0], sleep) == CUT
    assert clock[0] == NOW + 2 * charts.PAUSE
    green.remove(CUT)
    with pytest.raises(SystemExit, match="had a green short set"):
        charts.wait_for_green("o/r", PUSHED, lambda: clock[0], sleep)
    assert registry.pushed() == []


@pytest.mark.feature("ci-charts-published-from-green-dev-and-releases")
def test_the_workflow_starts_on_a_chart_change_on_dev_only() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    triggers = workflow[True]
    assert set(triggers) == {"push"}
    assert triggers["push"]["branches"] == ["dev"]
    assert f"{charts.SOURCE}/{charts.PREFIX}*/**" in triggers["push"]["paths"]
    assert problems(workflow) == []
    [job] = workflow["jobs"].values()
    assert job["permissions"]["packages"] == "write"
    assert job["timeout-minutes"] > charts.LIMIT.total_seconds() / 60
    assert job["steps"][-1]["run"].endswith('scripts.ci_chart_publish --commit "$GITHUB_SHA"\n')


@pytest.mark.feature("ci-charts-published-from-green-dev-and-releases")
def test_every_ci_chart_ships_a_readme_and_an_example_to_render() -> None:
    folders = sorted((ROOT / charts.SOURCE).glob(f"{charts.PREFIX}*"))
    assert folders
    for folder in folders:
        assert (folder / "README.md").is_file()
        assert list((folder / "examples").glob("*.yaml"))
        assert "annotations" not in yaml.safe_load((folder / "Chart.yaml").read_text())
