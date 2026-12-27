import ast
import subprocess

import pytest

from scripts.feature_checks import invite_ledger_address
from scripts.hive import join
from scripts.swarm import fresh_proof

BEFORE = "427f7e137a9a4b5110cb4348d6887916ec04283c"


@pytest.mark.feature("hive-invite-ledger-address")
def test_the_registered_check_reads_the_joined_ledger_address() -> None:
    assert fresh_proof.CHECKS["hive-invite-ledger-address"] is invite_ledger_address.holds
    assert invite_ledger_address.probe()
    assert invite_ledger_address.holds()


@pytest.mark.feature("hive-invite-ledger-address")
def test_the_check_is_red_on_the_commit_before_the_address_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    source = subprocess.run(
        ["git", "show", f"{BEFORE}:scripts/hive/join.py"],
        cwd=invite_ledger_address.ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    save = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == "save")
    namespace = vars(join).copy()
    exec(compile(ast.Module(body=[save], type_ignores=[]), f"{BEFORE}:join.save", "exec"), namespace)
    monkeypatch.setattr(join, "save", namespace["save"])
    assert not invite_ledger_address.probe()
