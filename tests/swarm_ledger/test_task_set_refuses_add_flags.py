"""Task set refuses the flags only task add reads, naming the FIELD=VALUE pair to use, and sends nothing."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm_ledger import ledger

SLUG = "taskset-2026-01-01"
AGENT = "planner@s"
LEAD = "task t1 was not changed: task set takes FIELD=VALUE pairs, not task add flags; "
PAIRED = [
    (["--description", "D"], "--description: use description=TEXT"),
    (["--territory", "a,b"], "--territory: use territory=AREA,AREA"),
    (["--depends-on", "t2"], "--depends-on: use depends_on=ID,ID"),
    (["--kind", "ops"], "--kind: use kind=KIND"),
    (["--must", "M"], "--must: use contract.must=TEXT"),
    (["--check", "C"], "--check: use contract.check=TEXT"),
    (["--judge", "J"], "--judge: use contract.judge=TEXT"),
    (["--push"], "--push: use contract.push=yes"),
    (["--artifact"], "--artifact: use artifact=yes"),
    (["--workstation"], "--workstation: use workstation=yes"),
    (["--profile", "qa"], "--profile: use profile=NAME"),
    (["--requires-harness", "codex"], "--requires-harness: use requires_harness=claude or requires_harness=codex"),
]
UNPAIRED = [["--gain", "0"], ["--workflow", "w"], ["--case", "c.json"]]


def serve(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def call(slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        assert slug == SLUG
        sent.extend(ops)
        return {"applied": [each["id"] for each in ops]}

    monkeypatch.setattr(ledger, "call", call)
    return sent


def task(*argv: str) -> None:
    ledger.cmd_task(ledger.build_parser().parse_args(["--slug", SLUG, "--as", AGENT, "task", *argv]))


def refusal(monkeypatch: pytest.MonkeyPatch, *argv: str) -> str:
    sent = serve(monkeypatch)
    with pytest.raises(SystemExit) as stopped:
        task("set", "t1", "state=open", *argv)
    assert sent == []
    assert isinstance(stopped.value.code, str)
    return stopped.value.code


def without_ids(sent: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in each.items() if key != "id"} for each in sent]


@pytest.mark.feature("task-set-refuses-add-only-flags")
def test_task_set_with_a_territory_flag_is_refused_naming_the_territory_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    message = refusal(monkeypatch, "--territory", "scripts/swarm,tests/swarm")
    assert message == LEAD + "--territory: use territory=AREA,AREA"


@pytest.mark.feature("task-set-refuses-add-only-flags")
@pytest.mark.parametrize(("flag", "pair"), PAIRED)
def test_task_set_refuses_each_add_only_flag_naming_its_pair(
    monkeypatch: pytest.MonkeyPatch, flag: list[str], pair: str
) -> None:
    assert refusal(monkeypatch, *flag) == LEAD + pair


@pytest.mark.feature("task-set-refuses-add-only-flags")
@pytest.mark.parametrize("flag", UNPAIRED)
def test_task_set_names_task_add_for_a_flag_no_pair_can_set(monkeypatch: pytest.MonkeyPatch, flag: list[str]) -> None:
    assert refusal(monkeypatch, *flag) == f"{LEAD}{flag[0]}: only task add sets it"


@pytest.mark.feature("task-set-refuses-add-only-flags")
def test_task_set_names_every_add_only_flag_it_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    message = refusal(monkeypatch, "--territory", "a", "--must", "M", "--gain", "2")
    assert message == LEAD + (
        "--territory: use territory=AREA,AREA; --must: use contract.must=TEXT; --gain: only task add sets it"
    )


@pytest.mark.feature("task-set-refuses-add-only-flags")
def test_task_set_with_only_pairs_sends_what_it_sends_today(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sent = serve(monkeypatch)
    task("set", "t1", "state=open", "territory=a,b", "contract.must=M", "artifact=yes", "requires_harness=codex")
    fields = {
        "state": "open",
        "territory": ["a", "b"],
        "contract": {"must": "M"},
        "artifact": True,
        "requires_harness": "codex",
    }
    assert without_ids(sent) == [{"op": "task_update", "by": AGENT, "item": "tasks/t1", "fields": fields}]
    assert json.loads(capsys.readouterr().out) == {"task": "t1", **fields}


@pytest.mark.feature("task-set-refuses-add-only-flags")
def test_task_set_from_a_namespace_without_the_add_flags_sends_its_pairs(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = serve(monkeypatch)
    ledger.cmd_task(SimpleNamespace(action="set", id="t1", values=["state=open"], slug=SLUG, name=AGENT))
    assert without_ids(sent) == [{"op": "task_update", "by": AGENT, "item": "tasks/t1", "fields": {"state": "open"}}]


@pytest.mark.feature("task-set-refuses-add-only-flags")
def test_task_add_with_the_same_flags_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = serve(monkeypatch)
    task(
        "add",
        "t3",
        "Title",
        "--description",
        "D",
        "--territory",
        "a,b",
        "--depends-on",
        "t2",
        "--kind",
        "ops",
        "--must",
        "M",
        "--check",
        "C",
        "--judge",
        "J",
        "--push",
        "--gain",
        "2",
        "--artifact",
        "--workstation",
        "--profile",
        "qa",
        "--requires-harness",
        "codex",
    )
    assert without_ids(sent) == [
        {
            "op": "task_add",
            "by": AGENT,
            "task": "t3",
            "title": "Title",
            "lane": "eng",
            "phase": "",
            "description": "D",
            "depends_on": ["t2"],
            "territory": ["a", "b"],
            "gain": 2.0,
            "contract": {"must": "M", "check": "C", "judge": "J", "push": "yes"},
            "artifact": True,
            "workstation": True,
            "kind": "ops",
            "profile": "qa",
            "requires_harness": "codex",
        }
    ]
