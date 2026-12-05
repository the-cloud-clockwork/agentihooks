"""The lab posts the required check of a pull request grade as `Gate — Required` only when the grader's delivery.yaml
sets lab.gate_required; every other grade keeps its lab names."""

import json
from pathlib import Path

import pytest

from tests.ci_lab.test_authoritative_checks import graded
from tests.ci_lab.test_scheduler import DELIVERY, _commit
from tests.ci_lab.test_scheduler import origin as origin

FLAGGED = {**DELIVERY["lab"], "gate_required": True}
GATED = json.dumps({"lab": FLAGGED})


@pytest.mark.feature("lab-posts-gate-required")
def test_a_pull_request_grade_whose_base_sets_the_flag_posts_its_required_check_as_gate_required(
    tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _, _ = origin
    gated = _commit(repo, {"delivery.yaml": GATED})
    head = _commit(repo, {"src/a.py": "a = 3\n", "docs/c.md": "d\n"})
    names = graded(tmp_path, monkeypatch, repo, [("pull_request", head, gated)])
    assert names == {head: ["lab-shadow/lint", "lab-shadow/docs", "Gate — Required"]}


@pytest.mark.feature("lab-posts-gate-required")
def test_a_head_setting_the_flag_itself_and_a_dev_push_grade_keep_the_shadow_required_name(
    tmp_path: Path, origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base, _ = origin
    head = _commit(repo, {"delivery.yaml": GATED, "src/a.py": "a = 3\n", "docs/c.md": "d\n"})
    names = graded(tmp_path, monkeypatch, repo, [("pull_request", head, base), ("push", head, base)])
    assert names == {head: ["lab-shadow/lint", "lab-shadow/docs", "lab-shadow/required"] * 2}
