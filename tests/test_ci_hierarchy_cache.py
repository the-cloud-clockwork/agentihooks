import json
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import ci_input_key

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("hierarchy-cost-cached-pass")
def test_a_cached_cost_pass_skips_both_matrices_but_keeps_a_successful_grade() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/hierarchy-cpu.yml").read_text())["jobs"]
    lookup = jobs["input-key"]
    key = next(step for step in lookup["steps"] if step.get("id") == "key")
    assert key["continue-on-error"] is True
    assert key["with"]["job"] == "hierarchy-cpu"
    assert key["with"]["base"] == "${{ steps.base.outputs.sha }}"
    for name in ("hierarchy", "load"):
        assert jobs[name]["needs"] == ["input-key"]
        assert jobs[name]["if"] == "${{ !cancelled() && needs.input-key.outputs.hit != 'true' }}"
    assert jobs["load"]["strategy"]["matrix"]["pair"] == [1, 2, 3, 4, 5]
    assert jobs["hierarchy"]["strategy"]["matrix"]["pair"] == [1, 2, 3, 4]
    grade = jobs["grade"]
    assert set(grade["needs"]) == {"input-key", "load", "hierarchy"}
    assert grade["if"] == "${{ !cancelled() }}"
    steps = grade["steps"]
    save = steps[-1]
    assert save["uses"] == "./.github/actions/input-key/save"
    assert "needs.input-key.outputs.hit != 'true'" in save["if"]
    assert "needs.input-key.outputs.key != ''" in save["if"]
    assert "success()" in save["if"]
    assert "github.ref == 'refs/heads/dev'" in save["if"]
    for step in steps[1:-1]:
        assert "needs.input-key.outputs.hit != 'true'" in step.get("if", "")
    required = next(step for step in steps if step.get("name") == "Refuse a missing or failed measurement shard")
    assert required["env"]["LOAD_RESULT"] == "${{ needs.load.result }}"
    assert required["env"]["HIERARCHY_RESULT"] == "${{ needs.hierarchy.result }}"
    assert '"$LOAD_RESULT" == success' in required["run"]
    assert '"$HIERARCHY_RESULT" == success' in required["run"]


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def _commit(root: Path, path: str, content: str) -> str:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    _git(root, "add", ".")
    _git(root, "-c", "user.name=Proof", "-c", "user.email=proof@example.invalid", "commit", "-qm", "input")
    return _git(root, "rev-parse", "HEAD")


@pytest.mark.feature("hierarchy-cost-cached-pass")
@pytest.mark.parametrize(
    "changed",
    [
        "scripts/swarm_ledger/ledger_server.py",
        "hooks/config.py",
        "profiles/default/profile.yml",
        "tests/conftest.py",
        "tests/ledger_load/gate.py",
        "tests/ledger_load/hierarchy_paired.py",
        "tests/swarm_ledger/operations_corpus.json.gz",
        "pyproject.toml",
        ".github/test-requirements.lock",
        ".github/test-excludes.txt",
        ".github/actions/setup-uv/action.yml",
        ".github/workflows/hierarchy-cpu.yml",
    ],
)
def test_docs_reuse_but_every_measured_input_invalidates_the_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    entry = json.loads((ROOT / ".github/input-keys.json").read_text())["hierarchy-cpu"]
    _git(tmp_path, "init", "-q")
    for path in set(entry["paths"] + entry["base_paths"] + list(ci_input_key.KEYER)):
        target = tmp_path / path
        if (ROOT / path).is_dir():
            target /= "input.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("initial")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"hierarchy-cpu": entry}))
    base = _commit(tmp_path, "docs/readme.md", "initial")
    monkeypatch.chdir(tmp_path)
    original = ci_input_key.key("hierarchy-cpu", base, "2026-12-23", registry=registry)
    docs = _commit(tmp_path, "docs/readme.md", "documentation only")
    assert ci_input_key.key("hierarchy-cpu", docs, "2026-12-23", registry=registry) == original
    measured = _commit(tmp_path, changed, "changed")
    assert ci_input_key.key("hierarchy-cpu", docs, "2026-12-23", registry=registry) != original
    if any(changed == path or changed.startswith(f"{path}/") for path in entry["base_paths"]):
        assert ci_input_key.key("hierarchy-cpu", measured, "2026-12-23", head=docs, registry=registry) != original
