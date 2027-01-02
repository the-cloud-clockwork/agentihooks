"""A unit part loads the dev coverage of its reused tests beside its tests and keeps it once they ended."""

import hashlib
import os
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
START = "Start the download of this shard's dev coverage"
TAKE = "Take this shard's dev coverage"
DOWNLOAD = "Download this shard's dev coverage"
KEEP = "Keep the reused tests' dev coverage"
MEMBERS = {
    ".coverage": "own",
    "reused-coverage/.coverage": "carried",
    "dep-inputs/a.jsonl": "{}",
    "js-coverage/capture-1.json": "{}",
}
GH = '#!/usr/bin/env bash\n[[ "$GH_TOKEN" == secret ]] || exit 1\nprintf "%s\\n" "$*" >> "$CALLS"\nprintf "%s" "$LISTED"\n'
CURL = """#!/usr/bin/env bash
if [[ "$*" == *redirect_url* ]]; then
  [[ "$(cat)" == "Authorization: Bearer secret" ]] || exit 1
  printf "%s" "https://blob.example/signed"
  exit 0
fi
[[ -z "${GH_TOKEN:-}" && "$*" != *blob.example* && "$(env)" != *blob.example* ]] || exit 1
[[ "$*" == *"-K -" && "$(cat)" == 'url = "https://blob.example/signed"' ]] || exit 1
until [[ -e "$RELEASE" ]]; do sleep 0.05; done
while [[ "$1" != -o ]]; do shift; done
cp "$ARCHIVE" "$2"
"""


def _steps() -> dict[str, dict[str, Any]]:
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "test.yml").read_text())["jobs"]
    return {step["name"]: step for step in jobs["unit"]["steps"] if "name" in step}


class _Part:
    """A runner that lists one stored archive and hands over its bytes once it is released."""

    def __init__(self, root: Path) -> None:
        self.runner, self.output, self.release = root / "runner", root / "output", root / "release"
        archive, binary = root / "stored.zip", root / "bin"
        for folder in (self.runner, binary):
            folder.mkdir()
        with zipfile.ZipFile(archive, "w") as stored:
            for name, text in MEMBERS.items():
                stored.writestr(name, text)
        for name, text in (("gh", GH), ("curl", CURL)):
            (binary / name).write_text(text)
            (binary / name).chmod(0o755)
        self.calls = root / "calls"
        self.env = {
            **os.environ,
            "PATH": f"{binary}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": str(self.runner),
            "GITHUB_OUTPUT": str(self.output),
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_API_URL": "https://api.example",
            "ARTIFACT": "coverage-3.12-7",
            "RECORD_RUN": "42",
            "ARCHIVE": str(archive),
            "RELEASE": str(self.release),
            "CALLS": str(self.calls),
            "LISTED": f"5 sha256:{hashlib.sha256(archive.read_bytes()).hexdigest()}",
        }

    def run(self, step: str, **env: str) -> subprocess.CompletedProcess[str]:
        command = ["bash", "-eo", "pipefail", "-c", _steps()[step]["run"]]
        return subprocess.run(command, env={**self.env, **env}, capture_output=True, text=True, timeout=20)

    def start(self) -> subprocess.CompletedProcess[str]:
        return self.run(START, GH_TOKEN="secret")

    def take(self) -> subprocess.CompletedProcess[str]:
        outputs = dict(line.split("=", 1) for line in self.written().splitlines())
        return self.run(TAKE, DOWNLOAD_PID=outputs.get("pid", ""))

    def written(self) -> str:
        return self.output.read_text() if self.output.exists() else ""

    def loaded(self) -> dict[str, str]:
        folder = self.runner / "dev-coverage"
        return {str(path.relative_to(folder)): path.read_text() for path in folder.rglob("*") if path.is_file()}


@pytest.mark.feature("dev-coverage-beside-tests")
def test_the_tests_start_while_the_dev_coverage_still_loads_and_every_file_arrives_after_them(tmp_path: Path) -> None:
    part = _Part(tmp_path)
    started = part.start()
    assert started.returncode == 0, started.stderr
    assert "actions/runs/42/artifacts?name=coverage-3.12-7&" in part.calls.read_text()
    assert part.loaded() == {}
    part.release.touch()
    taken = part.take()
    assert taken.returncode == 0, taken.stderr
    assert part.loaded() == MEMBERS
    assert "arrived=true" in part.written()


@pytest.mark.feature("dev-coverage-beside-tests")
@pytest.mark.parametrize("listed", ["5 sha256:" + "0" * 64, ""], ids=["torn archive", "no archive"])
def test_dev_coverage_that_did_not_arrive_whole_is_left_to_the_download_after_the_tests(
    tmp_path: Path, listed: str
) -> None:
    part = _Part(tmp_path)
    part.env["LISTED"] = listed
    part.release.touch()
    started = part.start()
    assert (started.returncode == 0) == bool(listed)
    taken = part.take()
    assert taken.returncode == 0, taken.stderr
    assert "::warning::" in taken.stdout
    assert part.loaded() == {}
    assert "arrived=true" not in part.written()


@pytest.mark.feature("dev-coverage-beside-tests")
def test_a_download_that_died_without_a_word_does_not_hold_the_part(tmp_path: Path) -> None:
    part = _Part(tmp_path)
    with subprocess.Popen(["true"]) as dead:
        os.waitid(os.P_PID, dead.pid, os.WEXITED | os.WNOWAIT)
        part.output.write_text(f"pid={dead.pid}\n")
        taken = part.take()
    assert taken.returncode == 0, taken.stderr
    assert "::warning::" in taken.stdout


@pytest.mark.feature("dev-coverage-beside-tests")
def test_only_the_start_of_the_download_comes_before_the_tests() -> None:
    steps = _steps()
    names = list(steps)
    order = [START, "Run tests", TAKE, DOWNLOAD, f"{DOWNLOAD}, attempt 2", KEEP, "Check the coverage database"]
    assert sorted(order, key=names.index) == order
    assert steps[START]["continue-on-error"] is True
    assert "steps.take-dev-coverage.outputs.arrived != 'true'" in steps[DOWNLOAD]["if"]


@pytest.mark.feature("dev-coverage-beside-tests")
def test_a_red_part_still_carries_its_reused_tests_and_hands_over_nothing_when_the_carry_failed() -> None:
    steps = _steps()
    for name in (TAKE, DOWNLOAD, KEEP):
        assert "!cancelled() && steps.tests.outcome != 'skipped' && needs.split.outputs.run != ''" in steps[name][
            "if"
        ].replace(" && steps.take-dev-coverage.outputs.arrived != 'true'", "")
    assert steps[KEEP]["id"] == "carry"
    for name in ("Build this shard's part of the test dependency manifest", "Summarize the executed lines"):
        assert "steps.carry.outcome != 'failure'" in steps[name]["if"]
