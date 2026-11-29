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
