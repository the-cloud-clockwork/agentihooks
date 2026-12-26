import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.swarm_ledger import expected_changes, page_replay

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
REVIEWED = {"reviewed_by": ["spec-reader"]}
OWNER = {"path": "stored.owner", "order": "Operator: keep who made the ledger", "matches": 2}
BODY = {"path": "response.body.owner", "order": "Operator: answer who made the ledger", "matches": 1}
PANEL = {"selector": "#sec-orders", "order": "Operator: add the orders panel", "matches": 1}
CALL = {"request": "GET /api/v1/ledgers/replay/orders", "order": "Operator: add the orders panel", "matches": 2}
RELEASED: list[dict[str, Any]] = [
    {"created": True, "stored": {"title": "Replay", "tasks": [{"id": "a"}, {"id": "b"}]}},
    {"response": {"status": 200, "body": '{"applied": ["j1"], "rejected": []}'}, "stored": {"title": "Replay"}},
]


def declare(side: Path, name: str, change: dict[str, Any]) -> None:
    folder = side / expected_changes.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps({**REVIEWED, **change}))


def with_owner() -> list[dict[str, Any]]:
    graded = copy.deepcopy(RELEASED)
    for answer in graded:
        answer["stored"]["owner"] = "boss"
    graded[1]["response"]["body"] = '{"applied": ["j1"], "rejected": [], "owner": "boss"}'
    return graded


@pytest.mark.feature("ledger-wanted-changes-declared")
def test_every_change_since_the_release_counts_and_a_released_one_does_not(tmp_path: Path) -> None:
    base, head = tmp_path / "base", tmp_path / "head"
    for side in (base, head):
        declare(side, "released.json", {"added": [{**PANEL, "selector": "#old"}]})
    declare(base, "edited.json", {"stored": [{**OWNER, "matches": 9}]})
    declare(head, "edited.json", {"stored": [OWNER]})
    declare(head, "first.json", {"added": [PANEL]})
    declare(head, "second.json", {"reviewed_by": ["standards-reader"], "added": [PANEL, CALL]})
    changes = expected_changes.declared(base, head)
    assert sorted(changes) == ["edited.json", "first.json", "second.json"]
    assert expected_changes.merged(changes, "stored") == [OWNER]
    contract = expected_changes.page_contract(changes)
    assert contract == {"reviewed_by": ["spec-reader", "standards-reader"], "added": [PANEL, CALL]}
    (tmp_path / "contract.json").write_text(json.dumps(contract))
    assert page_replay.load_contract(tmp_path / "contract.json", "added") == (
        {PANEL["selector"]: 1},
        {CALL["request"]: 2},
    )


@pytest.mark.feature("ledger-wanted-changes-declared")
def test_two_changes_that_count_one_name_differently_are_refused(tmp_path: Path) -> None:
    declare(tmp_path, "first.json", {"stored": [OWNER]})
    declare(tmp_path, "second.json", {"stored": [{**OWNER, "matches": 3}]})
    with pytest.raises(SystemExit, match=r"second\.json.*stored\.owner"):
        expected_changes.merged(expected_changes.declared(tmp_path / "base", tmp_path), "stored")


@pytest.mark.feature("ledger-wanted-changes-declared")
@pytest.mark.parametrize(
    "change",
    [
        [],
        REVIEWED,
        {"stored": [OWNER]},
        {"reviewed_by": [" "], "stored": [OWNER]},
        {**REVIEWED, "stored": []},
        {**REVIEWED, "stored": OWNER},
        {**REVIEWED, "stored": [OWNER], "note": "x"},
        {**REVIEWED, "stored": [{**OWNER, "order": " "}]},
        {**REVIEWED, "stored": [{**OWNER, "path": ""}]},
        {**REVIEWED, "stored": [{**OWNER, "matches": 0}]},
        {**REVIEWED, "stored": [{**OWNER, "matches": True}]},
        {**REVIEWED, "stored": [{"path": "stored.owner", "matches": 1}]},
    ],
)
def test_a_change_without_its_reason_count_or_reader_is_refused(tmp_path: Path, change: object) -> None:
    path = tmp_path / "change.json"
    path.write_text(json.dumps(change))
    with pytest.raises(SystemExit, match=r"change\.json"):
        expected_changes.load(path)


@pytest.mark.feature("ledger-wanted-changes-declared")
def test_only_declared_differences_of_the_stored_answers_pass() -> None:
    graded = with_owner()
    assert expected_changes.undeclared(RELEASED, RELEASED, []) == []
    assert expected_changes.undeclared(RELEASED, graded, [OWNER, BODY]) == []
    assert expected_changes.undeclared(RELEASED, graded, [OWNER]) == [
        "response.body.owner differs in 1 places and no expected change names it"
    ]
    assert expected_changes.undeclared(RELEASED, RELEASED, [OWNER]) == ["stored.owner names 2 places but 0 differ"]
    graded[0]["stored"]["title"] = "Other"
    assert expected_changes.undeclared(RELEASED, graded, [OWNER, BODY]) == [
        "stored.title differs in 1 places and no expected change names it"
    ]


def _swap(answers: list[dict[str, Any]]) -> None:
    answers[0]["stored"] = dict(reversed(answers[0]["stored"].items()))


def _spaced(answers: list[dict[str, Any]]) -> None:
    answers[1]["response"]["body"] += " "


def _grown(answers: list[dict[str, Any]]) -> None:
    answers[0]["stored"]["tasks"].append({"id": "c"})


def _nested(answers: list[dict[str, Any]]) -> None:
    answers[0]["stored"]["tasks"][1]["id"] = "c"


def _typed(answers: list[dict[str, Any]]) -> None:
    answers[0]["created"] = 1


def _dropped(answers: list[dict[str, Any]]) -> None:
    del answers[0]["stored"]["title"]


def _dotted(answers: list[dict[str, Any]]) -> None:
    answers[0]["stored.title"] = "x"


@pytest.mark.feature("ledger-wanted-changes-declared")
@pytest.mark.parametrize(
    ("change", "path"),
    [
        (_swap, "stored"),
        (_spaced, "response.body"),
        (_grown, "stored.tasks[]"),
        (_nested, "stored.tasks[].id"),
        (_typed, "created"),
        (_dropped, "stored.title"),
        (_dotted, '"stored.title"'),
    ],
)
def test_each_kind_of_difference_is_named_by_its_path(change: Any, path: str) -> None:
    graded = copy.deepcopy(RELEASED)
    change(graded)
    assert expected_changes.undeclared(RELEASED, graded, []) == [
        f"{path} differs in 1 places and no expected change names it"
    ]


@pytest.mark.feature("ledger-wanted-changes-declared")
def test_no_change_can_declare_a_different_number_of_answers() -> None:
    told = "the released replay gave 2 answers and the head 3; no change can declare that"
    assert expected_changes.undeclared(RELEASED, [*RELEASED, {}], [{**OWNER, "path": told}]) == [told]


def store_step(tmp_path: Path, graded: object, fault: object) -> subprocess.CompletedProcess[str]:
    for folder, answers in (("base", RELEASED), ("head", graded), ("fault-store", fault)):
        (tmp_path / folder).mkdir(exist_ok=True)
        (tmp_path / folder / "answers.json").write_text(json.dumps(answers))
    stub = tmp_path / "bin" / "python"
    stub.parent.mkdir()
    stub.write_text(
        f'#!/usr/bin/env bash\n[[ "$1" != -I ]] || exec "{sys.executable}" "$@"\ncp "$2/answers.json" "$4"\n'
    )
    stub.chmod(0o755)
    (tmp_path / "runner").mkdir()
    env = {**os.environ, "RUNNER_TEMP": str(tmp_path / "runner")}
    env["PATH"] = f"{stub.parent}{os.pathsep}{os.environ['PATH']}"
    return subprocess.run(
        ["bash", str(ROOT / "tests/swarm_ledger/equivalence.sh"), "store"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.feature("ledger-wanted-changes-declared")
def test_the_store_step_passes_a_declared_change_and_tells_its_reason(tmp_path: Path) -> None:
    declare(tmp_path / "head", "owner.json", {"stored": [OWNER, BODY]})
    result = store_step(tmp_path, with_owner(), RELEASED)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"stored.owner: {OWNER['order']}" in result.stdout
    assert "PASS" in result.stdout


@pytest.mark.feature("ledger-wanted-changes-declared")
def test_the_store_step_stops_an_undeclared_change(tmp_path: Path) -> None:
    result = store_step(tmp_path, with_owner(), [])
    assert result.returncode == 3
    assert "stored.owner differs in 2 places and no expected change names it" in result.stdout
    assert "PASS" not in result.stdout


@pytest.mark.feature("ledger-wanted-changes-declared")
def test_the_store_step_fails_when_the_planted_fault_looks_like_the_declared_head(tmp_path: Path) -> None:
    declare(tmp_path / "head", "owner.json", {"stored": [OWNER, BODY]})
    result = store_step(tmp_path, with_owner(), with_owner())
    assert result.returncode == 1
    assert "FAIL: planted checkbox fault escaped the equivalence check" in result.stdout


@pytest.mark.feature("ledger-wanted-changes-declared")
def test_every_declared_change_in_the_tree_can_be_read(tmp_path: Path) -> None:
    changes = expected_changes.declared(tmp_path, ROOT)
    expected_changes.merged(changes, "stored")
    if contract := expected_changes.page_contract(changes):
        (tmp_path / "contract.json").write_text(json.dumps(contract))
        page_replay.load_contract(tmp_path / "contract.json")
