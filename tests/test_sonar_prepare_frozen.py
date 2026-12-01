import json
from pathlib import Path

import pytest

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
