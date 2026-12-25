import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_frozen, gate_protected
from tests.test_gate_protected import _commit, _frozen_grade, _git, _hash, _put, _workflow

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
TARGETS = ["scripts/ci_reuse.py", "scripts/gate_protected.py"]


@pytest.fixture
def preparation_candidates() -> dict[str, str]:
    return json.loads((ROOT / "tests/registry/SONAR_PREPARATION_CANDIDATES.json").read_text())


@pytest.fixture
def preparation_base(tmp_path: Path, preparation_candidates: dict[str, str]) -> Path:
    _git(tmp_path, "init", "-q", "-b", "dev")
    _commit(tmp_path, {"test.yml": _workflow()}, {}, "base")
    frozen = {path: (ROOT / path).read_text() + "\n\n" for path in preparation_candidates}
    _put(tmp_path, {**frozen, gate_protected.FROZEN: (ROOT / gate_protected.FROZEN).read_text()}, "freeze")
    _git(tmp_path, "checkout", "-q", "-b", "pr")
    return tmp_path


def _rendering_inputs(preparation_candidates: dict[str, str]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    import runpy

    candidate = runpy.run_path(str(ROOT / ci_frozen.CANDIDATES / preparation_candidates["scripts/ci_reuse.py"]))
    gate = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["gate-required"]
    steps = getattr(gate_protected, "_without_lab_refresh")(gate["steps"])
    if "sonar-prepare" in gate["needs"]:
        steps = candidate["sonar_preparation"](steps, reverse=True)
        assert steps is not None
    return candidate, steps


@pytest.mark.feature("frozen-sonar-preparation-candidates")
def test_preparation_candidates_are_stored_with_their_announced_bytes(preparation_candidates: dict[str, str]) -> None:
    registry = json.loads((ROOT / gate_protected.FROZEN).read_text())
    assert set(preparation_candidates) == set(TARGETS)
    for path, blob in preparation_candidates.items():
        stored = ROOT / ci_frozen.CANDIDATES / blob
        assert stored.is_file(), path
        assert _git(ROOT, "hash-object", "--no-filters", str(stored)) == blob, path
        assert blob in registry[path], path


@pytest.mark.feature("frozen-sonar-preparation-candidates")
def test_preparation_rendering_keeps_the_exact_original_aggregation(preparation_candidates: dict[str, str]) -> None:
    candidate, steps = _rendering_inputs(preparation_candidates)
    prepared = candidate["sonar_preparation"](steps)
    assert prepared is not None
    assert '\n      + (if $scope == "full"' in prepared[0]["run"]
    assert 'has("sonar-prepare")' in prepared[0]["run"]
    assert candidate["sonar_preparation"](prepared, reverse=True) == steps
    changed = [
        {**prepared[0], "run": prepared[0]["run"].replace('has("sonar-prepare")', 'has("other-check")')},
        *prepared[1:],
    ]
    assert candidate["sonar_preparation"](changed, reverse=True) is None


@pytest.mark.feature("frozen-sonar-preparation-candidates")
def test_preparation_rendering_does_not_accept_a_partial_or_duplicate_form(
    preparation_candidates: dict[str, str],
) -> None:
    candidate, steps = _rendering_inputs(preparation_candidates)
    prepared = candidate["sonar_preparation"](steps)
    assert prepared is not None
    run = prepared[0]["run"]
    duplicated = [{**prepared[0], "run": run + run}, *prepared[1:]]
    partial = [
        {
            **prepared[0],
            "run": run.replace(
                ' or (.key == "sonar-prepare" and .value.result == "skipped" and $event != "pull_request")', ""
            ),
        },
        *prepared[1:],
    ]
    assert candidate["sonar_preparation"](duplicated, reverse=True) is None
    assert candidate["sonar_preparation"](partial, reverse=True) is None


@pytest.mark.feature("frozen-sonar-preparation-candidates")
@pytest.mark.parametrize("path", TARGETS)
def test_landing_the_exact_preparation_candidate_is_green(
    preparation_base: Path, preparation_candidates: dict[str, str], capsys: pytest.CaptureFixture[str], path: str
) -> None:
    blob = preparation_candidates[path]
    content = (ROOT / ci_frozen.CANDIDATES / blob).read_text()
    head = _put(preparation_base, {path: content}, "land")
    assert _git(preparation_base, "rev-parse", f"{head}:{path}") == blob
    code, output = _frozen_grade(preparation_base, head, capsys)
    assert code == 0, output


@pytest.mark.feature("frozen-sonar-preparation-candidates")
@pytest.mark.parametrize("path", TARGETS)
def test_a_changed_preparation_candidate_is_red(
    preparation_base: Path, preparation_candidates: dict[str, str], capsys: pytest.CaptureFixture[str], path: str
) -> None:
    content = (ROOT / ci_frozen.CANDIDATES / preparation_candidates[path]).read_text() + "\n"
    head = _put(preparation_base, {path: content}, "plant")
    code, output = _frozen_grade(preparation_base, head, capsys)
    assert code == 1
    assert f"The head changes the frozen gate file {path} to content" in output
    assert "announce its blob there by its own pull request first" in output


@pytest.mark.feature("frozen-sonar-preparation-candidates")
@pytest.mark.parametrize("path", TARGETS)
def test_announcing_and_activating_preparation_together_is_red(
    preparation_base: Path, preparation_candidates: dict[str, str], capsys: pytest.CaptureFixture[str], path: str
) -> None:
    content = (ROOT / ci_frozen.CANDIDATES / preparation_candidates[path]).read_text() + "\n"
    registry = json.loads((ROOT / gate_protected.FROZEN).read_text())
    registry[path].append(_hash(content))
    head = _put(preparation_base, {path: content, gate_protected.FROZEN: json.dumps(registry, indent=2) + "\n"}, "both")
    code, output = _frozen_grade(preparation_base, head, capsys)
    assert code == 1
    assert f"changes {gate_protected.FROZEN} and the frozen gate file {path} together" in output
