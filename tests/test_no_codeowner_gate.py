import json
import re
from pathlib import Path

import pytest
import yaml

from tests import count_floor

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.feature("delivery-without-codeowner-approval")


@pytest.mark.parametrize("directory", ["", ".github", "docs"])
@pytest.mark.feature("delivery-without-codeowner-approval")
def test_delivery_has_no_codeowners_file(directory: str) -> None:
    assert not (ROOT / directory / "CODEOWNERS").exists()


@pytest.mark.feature("delivery-without-codeowner-approval")
def test_workflows_have_no_codeowner_approval_step() -> None:
    paths = [path for path in (ROOT / ".github").rglob("*") if path.suffix in {".yml", ".yaml"}]
    for path in paths:
        document = yaml.safe_load(path.read_text())
        pending = [document]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                pending.extend(value.values())
                name = str(value.get("name", ""))
                assert not re.search(r"code[ _-]?owners?.*approv|approv.*code[ _-]?owners?", name, re.I), path
                run = str(value.get("run", ""))
                assert not re.search(r"count_floor\b[\s\S]*--approvals\b", run), path
                assert "TEST_COUNT_REVIEWED_HEAD" not in value, path
            elif isinstance(value, list):
                pending.extend(value)


@pytest.mark.parametrize("reviews", ["[]", "not readable JSON"])
@pytest.mark.feature("delivery-without-codeowner-approval")
def test_signed_retirement_needs_no_owner_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reviews: str) -> None:
    base, head = tmp_path / "base", tmp_path / "head"
    base.mkdir()
    head.mkdir()
    nodeid = "tests/test_removed.py::test_obsolete"
    ruling = {"reader": "standards-reader", "reason": "The operator retired human approval."}
    record = count_floor.retirement_path(head, nodeid)
    record.parent.mkdir()
    record.write_text(json.dumps({nodeid: ruling}))
    review_file = tmp_path / "reviews.json"
    review_file.write_text(reviews)
    monkeypatch.setenv("TEST_COUNT_REVIEWED_HEAD", "unapproved-head")
    monkeypatch.setenv("TEST_COUNT_REVIEWS", str(review_file))
    assert count_floor.retirements(base, head) == {nodeid: "standards-reader"}


@pytest.mark.feature("delivery-without-codeowner-approval")
def test_workflows_run_gate_modules() -> None:
    modules: set[str] = set()
    for workflow in (ROOT / ".github").rglob("*.yml"):
        modules |= set(re.findall(r"(?<!\S)-m\s+((?:scripts|tests)(?:\.\w+)+)", workflow.read_text()))
    paths = set()
    for module in modules:
        base = ROOT.joinpath(*module.split("."))
        files = [base / "__init__.py", base / "__main__.py"] if base.is_dir() else [base.with_suffix(".py")]
        for path in files:
            assert path.is_file(), module
            paths.add(path.relative_to(ROOT).as_posix())
    assert {
        "scripts/ci_wiring.py",
        "tests/leaks.py",
        "scripts/ci_lab/__init__.py",
        "scripts/ci_lab/__main__.py",
        "scripts/ci_test_plan.py",
        "scripts/ci_mutation/regrade.py",
        "scripts/ci_lab_smoke.py",
        "tests/tick_scale/gate.py",
        "tests/chaos/gate.py",
    } <= paths
