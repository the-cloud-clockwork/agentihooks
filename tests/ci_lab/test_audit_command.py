from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest

from scripts.ci_lab import __main__ as cli
from scripts.ci_lab import audit_command


@pytest.mark.feature("lab-production-promotion-audit")
def test_the_lab_command_dispatches_the_production_promotion_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Sequence[str], Mapping[str, str]]] = []

    def run(argv: Sequence[str], environ: Mapping[str, str]) -> int:
        calls.append((argv, environ))
        return 17

    monkeypatch.setattr(audit_command, "main", run)
    assert cli.main(["audit", "--head", "dev-head", "--run", "source-run"], {"MARK": "audit"}) == 17
    assert calls == [(["--head", "dev-head", "--run", "source-run"], {"MARK": "audit"})]


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("timeout", ["0", "-1", "nan", "inf"])
def test_command_refuses_unbounded_or_nonpositive_timeout(timeout: str) -> None:
    argv = [
        "--head",
        "a" * 40,
        "--run",
        "source",
        "--repo",
        "repo",
        "--ledger",
        "crew",
        "--url",
        "http://lab:8800",
        "--timeout",
        timeout,
    ]
    with pytest.raises(SystemExit) as error:
        audit_command.main(argv, {})
    assert error.value.code == 2


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("url", ["", "file:///lab", "http://user:password@lab", "https:///missing"])
def test_command_refuses_an_absent_or_credentialed_lab_url(url: str) -> None:
    argv = ["--head", "a" * 40, "--run", "source", "--repo", "repo", "--ledger", "crew", "--url", url]
    with pytest.raises(SystemExit) as error:
        audit_command.main(argv, {})
    assert error.value.code == 2
