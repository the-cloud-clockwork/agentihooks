"""The fresh session check of the dev push answers no once a push runs more than the short set or something else promotes."""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.feature_checks import dev_push_split
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("dev-push-runs-the-short-set")
@pytest.mark.parametrize(
    ("name", "kept", "broken"),
    [
        ("test.yml", "\non:\n", "\non:\n  push:\n    branches: [dev]\n"),
        ("dev-push.yml", "uses: ./.github/workflows/dev-short.yml", "uses: ./.github/workflows/test.yml"),
        ("dev-push.yml", "\njobs:\n", "\njobs:\n  sonar:\n    runs-on: ubuntu-latest\n"),
        ("dev-push.yml", "\njobs:\n", "\njobs:\n  gate-two:\n    uses: ./.github/workflows/promote.yml\n"),
        ("dev-short.yml", "\njobs:\n", "\njobs:\n  mutation:\n    runs-on: ubuntu-latest\n"),
        ("pages.yml", "\njobs:\n", "\njobs:\n  promote:\n    uses: ./.github/workflows/promote.yml\n"),
        ("promote.yml", "\non:\n", "\non:\n  workflow_call:\n"),
        ("promote.yml", " && github.ref == 'refs/heads/dev'\n", "\n"),
        (
            "pages.yml",
            "\njobs:\n",
            "\njobs:\n  two:\n    steps:\n      - run: python -m scripts.ci_gate_dispatch start-release\n",
        ),
        ("test.yml", " && needs.promotion-ready.result == 'success'", ""),
        ("test.yml", "promotion-ready]\n    if: ${{ ", "promotion-ready]\n    if: ${{ true || "),
        (
            "test.yml",
            "tick-scale, feature-suite, tick-pattern-tree, type-gate-tree, promotion-ready",
            "promotion-ready",
        ),
    ],
)
def test_the_check_fails_once_a_push_does_more_or_something_else_promotes(
    tmp_path: Path, name: str, kept: str, broken: str
) -> None:
    assert fresh_proof.CHECKS["dev-push-short-gate-promotes"] is dev_push_split.split
    folder = tmp_path / "workflows"
    shutil.copytree(dev_push_split.WORKFLOWS, folder)
    with patch.object(dev_push_split, "WORKFLOWS", folder):
        assert dev_push_split.split() is True
        text = (folder / name).read_text(encoding="utf-8")
        assert text.count(kept) == 1
        (folder / name).write_text(text.replace(kept, broken), encoding="utf-8")
        assert dev_push_split.split() is False
