import json
from pathlib import Path

import pytest

from scripts import ci_frozen, gate_protected
from scripts.feature_checks import protected_grader_later_only
from scripts.swarm import fresh_proof
from tests.test_gate_protected import _commit, _frozen_grade, _git, _hash, _put, _workflow

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[1]
_QUEUE_LAB_CANDIDATES = {
    "scripts/gate_protected.py": "36cee07047bd0dfe8e8c4acf229c548d377ccd8c",
    "scripts/ci_reuse.py": "6f8554f21eadceb527ff58074bc7c169594814e3",
}


@pytest.mark.feature("frozen-queue-lab-support-candidates")
def test_the_queue_lab_support_candidates_are_stored_and_announced() -> None:
    registry = json.loads((_ROOT / gate_protected.FROZEN).read_text())
    for frozen_path, blob in _QUEUE_LAB_CANDIDATES.items():
        stored = _ROOT / ci_frozen.CANDIDATES / blob
        assert stored.is_file(), frozen_path
        assert _git(_ROOT, "hash-object", "--no-filters", str(stored)) == blob, frozen_path
        assert blob in registry[frozen_path], frozen_path


@pytest.fixture
def queue_lab_base(tmp_path: Path) -> Path:
    """Return a repository whose frozen base differs from both the accepted and planted content."""
    _git(tmp_path, "init", "-q", "-b", "dev")
    _commit(tmp_path, {"test.yml": _workflow()}, {}, "base")
    frozen = {path: (_ROOT / path).read_text() + "\n\n" for path in _QUEUE_LAB_CANDIDATES}
    _put(tmp_path, {**frozen, gate_protected.FROZEN: (_ROOT / gate_protected.FROZEN).read_text()}, "freeze")
    _git(tmp_path, "checkout", "-q", "-b", "pr")
    return tmp_path


def _candidate(frozen_path: str) -> str:
    return (_ROOT / ci_frozen.CANDIDATES / _QUEUE_LAB_CANDIDATES[frozen_path]).read_text()


@pytest.mark.feature("frozen-queue-lab-support-candidates")
@pytest.mark.parametrize("frozen_path", sorted(_QUEUE_LAB_CANDIDATES))
def test_landing_a_queue_lab_support_candidate_is_green(
    queue_lab_base: Path, capsys: pytest.CaptureFixture[str], frozen_path: str
) -> None:
    assert _git(queue_lab_base, "rev-parse", f"dev:{frozen_path}") != _QUEUE_LAB_CANDIDATES[frozen_path]
    head = _put(queue_lab_base, {frozen_path: _candidate(frozen_path)}, "land")
    assert _git(queue_lab_base, "rev-parse", f"{head}:{frozen_path}") == _QUEUE_LAB_CANDIDATES[frozen_path]
    code, out = _frozen_grade(queue_lab_base, head, capsys)
    assert code == 0, out
    assert out.endswith(": 0 protected gate problems\n"), out


@pytest.mark.feature("frozen-queue-lab-support-candidates")
@pytest.mark.parametrize("frozen_path", sorted(_QUEUE_LAB_CANDIDATES))
def test_an_unannounced_variant_of_a_queue_lab_support_candidate_is_red(
    queue_lab_base: Path, capsys: pytest.CaptureFixture[str], frozen_path: str
) -> None:
    head = _put(queue_lab_base, {frozen_path: _candidate(frozen_path) + "\n"}, "plant")
    code, out = _frozen_grade(queue_lab_base, head, capsys)
    assert code == 1
    assert (
        f"::error::The head changes the frozen gate file {frozen_path} to content {gate_protected.FROZEN} "
        "on the base does not accept; announce its blob there by its own pull request first.\n"
    ) in out


@pytest.mark.feature("frozen-queue-lab-support-candidates")
@pytest.mark.parametrize("frozen_path", sorted(_QUEUE_LAB_CANDIDATES))
def test_announcing_and_landing_a_queue_lab_support_candidate_together_is_red(
    queue_lab_base: Path, capsys: pytest.CaptureFixture[str], frozen_path: str
) -> None:
    planted = _candidate(frozen_path) + "\n"
    registry = json.loads((_ROOT / gate_protected.FROZEN).read_text())
    registry[frozen_path].append(_hash(planted))
    head = _put(
        queue_lab_base, {frozen_path: planted, gate_protected.FROZEN: json.dumps(registry, indent=2) + "\n"}, "both"
    )
    code, out = _frozen_grade(queue_lab_base, head, capsys)
    assert code == 1
    assert (
        f"::error::The head changes {gate_protected.FROZEN} and the frozen gate file {frozen_path} together; "
        "land the registry by its own pull request first.\n"
    ) in out


@pytest.mark.feature("frozen-gate-accepts-only-later-announcements")
def test_restoring_a_revision_announced_before_the_base_one_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(tmp_path, "init", "-q", "-b", "dev")
    _commit(tmp_path, {"test.yml": _workflow()}, {}, "base")
    registry = json.dumps({"scripts/gate.py": [_hash("old\n"), _hash("new\n"), _hash("later\n")]})
    _put(tmp_path, {"scripts/gate.py": "new\n", gate_protected.FROZEN: registry}, "freeze")
    _git(tmp_path, "checkout", "-q", "-b", "forward")
    assert _frozen_grade(tmp_path, _put(tmp_path, {"scripts/gate.py": "later\n"}, "forward"), capsys)[0] == 0
    _git(tmp_path, "checkout", "-q", "-b", "restore")
    code, out = _frozen_grade(tmp_path, _put(tmp_path, {"scripts/gate.py": "old\n"}, "restore"), capsys)
    assert code == 1
    assert "::error::The head changes the frozen gate file scripts/gate.py to content" in out


@pytest.mark.feature("frozen-gate-accepts-only-later-announcements")
def test_a_revision_rolled_back_by_a_new_announcement_stays_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(tmp_path, "init", "-q", "-b", "dev")
    _commit(tmp_path, {"test.yml": _workflow()}, {}, "base")
    registry = json.dumps({"scripts/gate.py": [_hash("old\n"), _hash("weak\n"), _hash("old\n")]})
    _put(tmp_path, {"scripts/gate.py": "weak\n", gate_protected.FROZEN: registry}, "freeze")
    _git(tmp_path, "checkout", "-q", "-b", "rollback")
    assert _frozen_grade(tmp_path, _put(tmp_path, {"scripts/gate.py": "old\n"}, "rollback"), capsys)[0] == 0
    _git(tmp_path, "checkout", "-q", "dev")
    _put(tmp_path, {"scripts/gate.py": "old\n"}, "rolled back")
    _git(tmp_path, "checkout", "-q", "-b", "return")
    code, out = _frozen_grade(tmp_path, _put(tmp_path, {"scripts/gate.py": "weak\n"}, "return"), capsys)
    assert code == 1
    assert "::error::The head changes the frozen gate file scripts/gate.py to content" in out


@pytest.mark.feature("frozen-gate-accepts-only-later-announcements")
def test_the_registered_later_only_check_passes_on_the_installed_grader() -> None:
    assert fresh_proof.CHECKS["protected-grader-later-only"] is protected_grader_later_only.holds
    assert protected_grader_later_only.holds() is True
    assert protected_grader_later_only.probe() is True


@pytest.mark.feature("frozen-gate-accepts-only-later-announcements")
@pytest.mark.parametrize("kept", [None, 0], ids=["any-announced-version-lands", "nothing-lands"])
def test_the_later_only_check_fails_once_the_rule_is_gone(monkeypatch: pytest.MonkeyPatch, kept: int | None) -> None:
    monkeypatch.setattr(gate_protected, "_announced_after", lambda accepted, _blob: accepted[:kept])
    assert protected_grader_later_only.probe() is False
