"""The fresh session check of the release answers no once it loses its own run or lock, or the gate waits for it."""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.feature_checks import release_apart
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

START = 'run: python -m scripts.ci_gate_dispatch start-release --head "$HEAD" --gate "$GITHUB_RUN_ID"\n'


@pytest.mark.feature("release-runs-apart-from-the-gate")
@pytest.mark.parametrize(
    ("name", "kept", "broken"),
    [
        ("promote.yml", "\non:\n", "\non:\n  workflow_call:\n"),
        ("promote.yml", "group: release-version\n", "group: promotion-dev\n"),
        ("promote.yml", "cancel-in-progress: false\n", "cancel-in-progress: true\n"),
        ("promote.yml", "\njobs:\n", "\njobs:\n  second:\n    runs-on: ubuntu-latest\n    steps: []\n"),
        ("pages.yml", "\njobs:\n", "\njobs:\n  two:\n    concurrency: release-version\n    steps: []\n"),
        ("test.yml", "\njobs:\n", "\njobs:\n  two:\n    uses: ./.github/workflows/promote.yml\n"),
        ("test.yml", "    name: release start\n", "    name: release start\n    concurrency: release-version\n"),
        ("test.yml", START, f"{START}      - run: gh run watch\n"),
        (
            "test.yml",
            START,
            f"{START}      - uses: actions/github-script@v7\n        with:\n          script: wait()\n",
        ),
        ("test.yml", START, "run: python -m scripts.ci_release\n"),
    ],
)
def test_the_check_fails_once_the_release_is_not_apart_from_the_gate(
    tmp_path: Path, name: str, kept: str, broken: str
) -> None:
    assert fresh_proof.CHECKS["release-runs-apart"] is release_apart.apart
    folder = tmp_path / "workflows"
    shutil.copytree(release_apart.WORKFLOWS, folder)
    with patch.object(release_apart, "WORKFLOWS", folder):
        assert release_apart.apart() is True
        text = (folder / name).read_text(encoding="utf-8")
        assert text.count(kept) == 1
        (folder / name).write_text(text.replace(kept, broken), encoding="utf-8")
        assert release_apart.apart() is False
