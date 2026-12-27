import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import fresh_proof


@pytest.mark.feature("quota-check-reads-lock")
def test_the_quota_check_rejects_inputs_read_under_the_placement_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import tick
    from scripts.tick import quota_path

    check = fresh_proof.CHECKS["quota-pass-recovery"]
    assert check()
    outside = quota_path.gather_by

    def locked(*args: Any) -> dict[str, Any]:
        with tick.PLACING:
            return outside(*args)

    monkeypatch.setattr(quota_path, "gather_by", locked)
    assert not check()


@pytest.mark.feature("quota-check-reads-lock")
def test_the_quota_check_rejects_the_exact_code_before_the_lock_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import tick
    from scripts.tick import quota_path

    check = fresh_proof.CHECKS["quota-pass-recovery"]
    assert check()
    source = subprocess.run(
        ["git", "show", "de4ced4f0cb01cb034b05129d679180089d9f53d^:scripts/tick/quota_path.py"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=True,
    )
    path = tmp_path / "quota_path_before_repair.py"
    path.write_text(source.stdout)
    spec = importlib.util.spec_from_file_location(quota_path.__name__, path)
    assert spec is not None and spec.loader is not None
    parent = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, quota_path.__name__, parent)
    monkeypatch.setattr(tick, "quota_path", parent)
    spec.loader.exec_module(parent)
    assert not check()


@pytest.mark.feature("quota-check-reads-lock")
def test_quota_type_diagnostics() -> None:
    from scripts import type_gate

    paths = ["scripts/feature_checks/registered/quota_pass_recovery.py", "tests/swarm/test_quota_fresh_proof.py"]
    report = type_gate._check(Path(__file__).resolve().parents[2], paths)
    errors = [item for item in report if item["severity"] == "error" and any(item["file"].endswith(path) for path in paths)]
    assert not errors, errors
