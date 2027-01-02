import inspect
from textwrap import dedent
from typing import Any

import pytest

from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-gate-read-pauses-fresh-check")
@pytest.mark.parametrize("fault", ["pause", "client"])
def test_gate_read_check_detects_each_removed_repair(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.ci_lab import github_gate

    if fault == "pause":
        monkeypatch.setattr(github_gate, "PAUSE_S", 0)
    else:
        monkeypatch.setattr(github_gate.Reader, "client", lambda self, repo: self.api(repo))
    assert fresh_proof.CHECKS["lab-gate-read-pauses"]()


@pytest.mark.feature("size-scan-statements-fresh-check")
def test_size_check_detects_expression_traversal(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import size_limits

    source = dedent(inspect.getsource(size_limits.functions)).replace("elif not isinstance(child, ast.expr):", "else:")
    namespace: dict[str, Any] = dict(vars(size_limits))
    exec(compile(source, "<expression-walking-size-scan>", "exec"), namespace)
    monkeypatch.setattr(size_limits, "functions", namespace["functions"])
    assert fresh_proof.CHECKS["size-scan-statements"]()


@pytest.mark.feature("lab-gate-read-pauses-fresh-check", "size-scan-statements-fresh-check")
def test_doc_repair_checks_pass_without_output(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["lab-gate-read-pauses"]()
    assert fresh_proof.CHECKS["size-scan-statements"]()
    assert capsys.readouterr() == ("", "")
