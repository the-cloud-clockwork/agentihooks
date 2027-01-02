from collections.abc import Mapping
from typing import Any

import pytest

from hooks.context import plan_read_guard as guard
from scripts.feature_checks.registered import plan_guard_reads_table_text as fresh


def answer_for(monkeypatch: pytest.MonkeyPatch, command: str, answer: str | None) -> None:
    judge = guard.check

    def planted(payload: dict[str, Any], environ: Mapping[str, str] | None = None) -> str | None:
        return answer if payload["tool_input"]["command"] == command else judge(payload, environ)

    monkeypatch.setattr(guard, "check", planted)


@pytest.mark.feature("plan-guard-reads-table-text")
def test_fresh_check_tells_tables_from_plan_artifacts() -> None:
    assert fresh.check()


@pytest.mark.feature("plan-guard-reads-table-text")
@pytest.mark.parametrize("table", fresh.TABLES)
def test_fresh_check_fails_once_a_table_is_refused(monkeypatch: pytest.MonkeyPatch, table: str) -> None:
    answer_for(monkeypatch, table, "BLOCKED")
    assert not fresh.check()


@pytest.mark.feature("plan-guard-reads-table-text")
@pytest.mark.parametrize("artifact", fresh.ARTIFACTS)
def test_fresh_check_fails_once_a_plan_artifact_passes(monkeypatch: pytest.MonkeyPatch, artifact: str) -> None:
    answer_for(monkeypatch, artifact, None)
    assert not fresh.check()
