import subprocess
from typing import Any

import pytest

from scripts.drills import work_ledger
from scripts.swarm import fresh_proof

CHECK = "drill-compare-names-rows"


@pytest.mark.feature("drill-compare-summary-names-rows")
def test_registered_check_plays_the_summary_without_external_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: object, **kwargs: object) -> None:
        raise AssertionError("the check must use only its two tiny snapshot files")

    monkeypatch.setattr(subprocess, "run", refused)
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("drill-compare-summary-names-rows")
@pytest.mark.parametrize("broken", ["identities", "reasons", "flat", "untimed", "payload", "counts", "exit"])
def test_registered_check_rejects_an_incomplete_or_leaking_summary(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    original = work_ledger.summary
    main = work_ledger.main

    def changed(result: dict[str, Any]) -> dict[str, Any]:
        report = original(result)
        if broken == "identities":
            report.pop("lost_rows")
        elif broken == "reasons":
            report.pop("unproven_reasons")
        elif broken == "flat":
            report["unproven_reasons"] = {"inbox": report["unproven"]}
        elif broken == "untimed":
            report.pop("untimed_rows")
        elif broken == "payload":
            report["lost_rows"][0]["input_prompt"] = "private payload"
        elif broken == "counts":
            report["lost"] = 0
        return report

    def changed_exit(argv: list[str] | None = None) -> int:
        main(argv)
        return 0

    monkeypatch.setattr(work_ledger, "summary", changed)
    if broken == "exit":
        monkeypatch.setattr(work_ledger, "main", changed_exit)
    assert fresh_proof.CHECKS[CHECK]() is False
