import json
from pathlib import Path
from unittest.mock import patch

import pytest

from hooks.context import enforcement, profile_chain
from scripts.swarm import fresh_proof, quota_refresh

pytestmark = pytest.mark.feature("swarm-fix-fresh-session-proof")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("The swarm is open, at most 20 agents.", True),
        ("The swarm is paused.", False),
        ("The swarm is open. The swarm is paused.", False),
    ],
)
@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_how_we_work_check_reads_the_effective_loaded_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: str, expected: bool
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    path = bundle / "enforcements.json"
    path.write_text(json.dumps({"enforcements": [{"id": "bundle-how-we-work", "message": message}]}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(bundle)}})
    assert fresh_proof.CHECKS["how-we-work-open"]() is expected
    with patch.object(
        enforcement, "_load_local_enforcements", return_value=[{"id": "bundle-how-we-work", "message": "Paused"}]
    ):
        assert not fresh_proof.CHECKS["how-we-work-open"]()
    path.write_text(json.dumps({"enforcements": []}))
    assert not fresh_proof.CHECKS["how-we-work-open"]()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_how_we_work_check_refuses_an_expired_instruction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"id": "bundle-how-we-work", "message": "The swarm is open.", "ends_at": "2000-01-01T00:00:00Z"}
    (tmp_path / "enforcements.json").write_text(json.dumps({"enforcements": [row]}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(tmp_path)}})
    assert not fresh_proof.CHECKS["how-we-work-open"]()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_quota_answer_check_fails_if_the_runner_does_not_store_its_answer() -> None:
    check = fresh_proof.CHECKS["quota-refresh-answer"]
    assert check()
    with patch.object(quota_refresh, "store_page", return_value=None):
        assert not check()
    with patch.object(quota_refresh, "store_page", side_effect=RuntimeError("write failed")):
        assert not check()


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_type_diagnostic() -> None:
    import subprocess
    import sys

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "basedpyright",
            "--outputjson",
            "scripts/swarm/fresh_proof.py",
            "scripts/swarm/fresh_checks.py",
        ],
        capture_output=True,
        text=True,
    )
    report = json.loads(result.stdout)
    errors = [row for row in report["generalDiagnostics"] if row["severity"] == "error"]
    assert not errors, json.dumps(errors)
