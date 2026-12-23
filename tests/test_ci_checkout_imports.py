"""The branch lane job checks out every file its grader imports."""

from pathlib import Path

import pytest
import yaml

from scripts import ci_checkout_imports, gate_protected

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("branch-lanes-checkout-imports")
def test_the_branch_lane_checkout_holds_every_file_the_grader_imports() -> None:
    assert ci_checkout_imports.absent(ROOT) == []


@pytest.mark.feature("branch-lanes-checkout-imports")
def test_the_protected_grader_admits_the_checkout_list_the_job_carries() -> None:
    workflow = yaml.safe_load((ROOT / ci_checkout_imports.WORKFLOW).read_text())
    listed = workflow["jobs"]["grade"]["steps"][0]["with"]["sparse-checkout"]
    assert listed == gate_protected.IMPORTS_PREFLIGHT_CHECKOUT["sparse-checkout"] + "/.github/ci-tools/\n"


@pytest.mark.feature("branch-lanes-checkout-imports")
def test_an_import_at_any_depth_that_leaves_the_checkout_list_is_named(tmp_path: Path) -> None:
    files = {
        "scripts/__init__.py": "from scripts import gh_audit\n",
        "scripts/gh_audit.py": "",
        "scripts/ci_branch_lanes.py": "import json\n\n\ndef late():\n    from scripts.pack.leaf import name\n",
        "scripts/pack/__init__.py": "from . import sibling\n",
        "scripts/pack/leaf.py": "import scripts.plain\n",
        "scripts/pack/sibling.py": "from .leaf import name\n",
        "scripts/plain.py": "",
        "scripts/unused.py": "",
    }
    for name, body in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(body)
    workflow = tmp_path / ci_checkout_imports.WORKFLOW
    workflow.parent.mkdir(parents=True)

    def absent(*entries: str) -> list[str]:
        listed = "".join(f"            {entry}\n" for entry in entries)
        workflow.write_text(
            f"jobs:\n  grade:\n    steps:\n      - with:\n          sparse-checkout: |\n{listed}", encoding="utf-8"
        )
        return ci_checkout_imports.absent(tmp_path)

    top = ("/scripts/__init__.py", "/scripts/ci_branch_lanes.py")
    assert absent(*top) == [
        "/scripts/pack/__init__.py",
        "/scripts/pack/leaf.py",
        "/scripts/pack/sibling.py",
        "/scripts/plain.py",
    ]
    assert absent(*top, "/scripts/pack/") == ["/scripts/plain.py"]
    assert absent(*top, "/scripts/pack/", "/scripts/plain.py") == []
