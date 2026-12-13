from pathlib import Path

import pytest

from scripts.swarm_ledger import ledger, ledger_kinds, ledger_tasks, new_ledger
from scripts.swarm_ledger import ledger_core as core
from tests.swarm_ledger import legacy_page

SLUG = "regression-2026-12-06"


@pytest.fixture(autouse=True)
def gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_add", ledger_tasks)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_update", ledger_tasks)
    content = {
        "title": "Demo",
        "overview": "o",
        "sources": [],
        "phases": [
            {"title": "Regressions from the priorities doc", "description": "d"},
            {"title": "Build", "description": "Fix every Regression the operator found"},
            {"title": "Polish", "description": "d"},
        ],
    }
    html_path, _ = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    core.sync(SLUG)


def added(phase: str, **fields: object) -> dict:
    op = {"op": "task_add", "id": f"add-{phase}", "by": "master@abcdef-0001", "task": "t9", "title": "x"}
    state, rejected = core.sync(SLUG, ops=[{**op, "lane": "eng", "phase": phase, **fields}])
    assert rejected == []
    return next(t for t in state["tasks"] if t["id"] == "t9")


@pytest.mark.feature("regression-task-four-protections")
def test_a_task_added_in_a_phase_naming_regressions_carries_the_regression_contract() -> None:
    assert added("p1")["contract"] == {"regression": "yes"}


@pytest.mark.parametrize("phase", ["p2", "p3"])
def test_a_task_added_elsewhere_carries_no_regression_contract(phase: str) -> None:
    assert "contract" not in added(phase)


def test_an_explicit_regression_no_is_kept() -> None:
    assert added("p1", contract={"regression": "no"})["contract"] == {"regression": "no"}


def test_other_contract_keys_survive_the_phase_flag() -> None:
    assert added("p1", contract={"push": "yes"})["contract"] == {"push": "yes", "regression": "yes"}


def test_task_add_regression_option_sets_the_flag_and_task_set_refuses_it() -> None:
    parser = ledger.build_parser()
    args = parser.parse_args(["--slug", SLUG, "--as", "liaison", "task", "add", "t1", "Fix", "--regression"])
    assert ledger._task_add_fields(args)["contract"] == {"regression": "yes"}
    unset = parser.parse_args(["--slug", SLUG, "--as", "liaison", "task", "add", "t1", "Fix"])
    assert "contract" not in ledger._task_add_fields(unset)
    refused = parser.parse_args(["--slug", SLUG, "--as", "liaison", "task", "set", "t1", "title=y", "--regression"])
    with pytest.raises(SystemExit, match="--regression: use contract.regression=yes"):
        ledger.refuse_set_add_flags(refused)


def test_task_add_help_names_the_regression_contract(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        ledger.build_parser().parse_args(["task", "add", "--help"])
    shown = " ".join(capsys.readouterr().out.split())
    assert (
        "--regression contract: done needs a feature map entry naming a Semgrep rule, a smoke test and a regression test"
        in shown
    )


@pytest.mark.parametrize(
    ("contract", "title", "expected"),
    [
        ({}, "Regressions from the priorities doc", {"contract": {"regression": "yes"}}),
        ({"push": "yes"}, "One regression", {"contract": {"push": "yes", "regression": "yes"}}),
        ({"regression": "no"}, "Regressions", {"contract": {"regression": "no"}}),
        ({}, "Build", {}),
        ({}, None, {}),
        ({"push": "yes"}, "Polish", {"contract": {"push": "yes"}}),
    ],
)
def test_phase_contract_flags_only_unset_tasks_in_a_regressions_phase(
    contract: dict[str, str], title: str | None, expected: dict[str, dict[str, str]]
) -> None:
    assert ledger_kinds.phase_contract(contract, {"title": title}) == expected


def test_phase_contract_reads_no_flag_from_a_phase_without_a_title() -> None:
    assert ledger_kinds.phase_contract({}, {}) == {}
