import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.seats import SeatMemory, SwarmCulture
from scripts.swarm import cli, instruction_cli
from scripts.swarm.cli_parser import build_parser
from scripts.swarm.store import SwarmError

RECORDS = """# Recorded operator orders

## Seat canon aaaa

Never create a new GitHub App

## Swarm culture bbbb

Close every probe pane you open.
"""


@pytest.fixture
def client() -> Any:
    from fakeredis import FakeRedis

    return FakeRedis(decode_responses=True)


@pytest.fixture
def store(client: Any) -> Any:
    def config(slug: str) -> None:
        assert slug == "probe"

    return SimpleNamespace(memory=SeatMemory(client), culture=SwarmCulture(client), config=config)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    records = "profiles/master/operator-rule-sources.md"
    rules = [
        {"id": f"operator-{number}", "words": words, "date": None, "source": {"path": records, "text": words}}
        for number, words in (("a", "Never create a new GitHub App"), ("b", "Close every probe pane you open."))
    ]
    (tmp_path / "operator-rules.json").write_text(json.dumps({"version": 1, "rules": rules}))
    (tmp_path / "profiles/master").mkdir(parents=True)
    (tmp_path / records).write_text(RECORDS)
    return tmp_path


def seed(store: Any, client: Any) -> None:
    client.set(store.culture.key("probe"), "# Culture\n\n- Close every probe pane\n  you open.\n")
    note = {"occupant": "master", "text": "never create a new GitHub App", "at": 1, "maturity": "canon"}
    retired = {**note, "text": "Close every probe pane you open.", "retired": {"by": "master"}}
    client.rpush(store.memory.key("master@probe", "learned"), json.dumps(note), json.dumps(retired))


@pytest.mark.feature("operator-rules-docs-culture")
def test_smoke_culture_check_reports_and_writes_nothing(
    store: Any, client: Any, bundle: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(store, client)
    before = {key: client.dump(key) for key in client.keys("*")}
    args = build_parser().parse_args(["probe", "culture", "check", "--bundle", str(bundle)])
    cli.cmd_culture(store, args)
    assert json.loads(capsys.readouterr().out) == {
        "swarm": "probe",
        "checked": 2,
        "present": ["operator-a", "operator-b"],
        "missing": [],
    }
    assert {key: client.dump(key) for key in client.keys("*")} == before


@pytest.mark.feature("operator-rules-docs-culture")
def test_smoke_culture_check_names_a_rule_missing_from_culture_and_canon(
    store: Any, client: Any, bundle: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client.set(store.culture.key("probe"), "# Culture\n\n- Close every probe pane you open.\n")
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "check", "--bundle", str(bundle)]))
    report = json.loads(capsys.readouterr().out)
    assert report["missing"] == [{"id": "operator-a", "kind": "canon", "words": "Never create a new GitHub App"}]


@pytest.mark.feature("operator-rules-docs-culture")
def test_smoke_culture_check_reads_canon_from_every_master_seat_only(
    store: Any, client: Any, bundle: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    note = {"occupant": "master", "text": "Never create a new GitHub App", "at": 1, "maturity": "canon"}
    pane = {**note, "text": "Close every probe pane you open."}
    client.rpush(store.memory.key("master-2@probe", "learned"), json.dumps(note))
    client.rpush(store.memory.key("eng-1@probe", "learned"), json.dumps(pane))
    client.sadd(store.memory.learned_index("probe"), "master-2@probe", "eng-1@probe")
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "check", "--bundle", str(bundle)]))
    report = json.loads(capsys.readouterr().out)
    assert (report["present"], [rule["id"] for rule in report["missing"]]) == (["operator-a"], ["operator-b"])


@pytest.mark.feature("operator-rules-docs-culture")
def test_smoke_culture_check_finds_the_linked_bundle(
    store: Any, client: Any, bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(store, client)
    monkeypatch.setattr(instruction_cli, "linked_bundle", lambda: bundle)
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "check"]))
    assert json.loads(capsys.readouterr().out)["checked"] == 2


@pytest.mark.feature("operator-rules-docs-culture")
def test_smoke_culture_check_without_a_register_is_a_swarm_error(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(instruction_cli, "linked_bundle", lambda: None)
    with pytest.raises(SwarmError, match="bundle"):
        cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "check"]))
    with pytest.raises(SwarmError, match="operator-rules.json"):
        cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "check", "--bundle", str(tmp_path)]))


@pytest.mark.feature("operator-rules-docs-culture")
def test_culture_check_without_a_bundle_says_how_to_name_one(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(instruction_cli, "linked_bundle", lambda: None)
    expected = "^culture check needs the linked bundle; install with a bundle or pass --bundle PATH$"
    with pytest.raises(SwarmError, match=expected):
        instruction_cli.culture_check(store, "probe", "")


@pytest.mark.feature("operator-rules-docs-culture")
def test_culture_check_ignores_master_notes_that_are_not_live_canon(
    store: Any, client: Any, bundle: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    insight = {"occupant": "master", "text": "Never create a new GitHub App", "at": 1, "maturity": "insight"}
    retired = {
        "occupant": "master",
        "text": "Close every probe pane you open.",
        "at": 2,
        "maturity": "canon",
        "retired": {"by": "master"},
    }
    client.set(store.culture.key("probe"), "# Culture\n")
    client.rpush(store.memory.key("master@probe", "learned"), json.dumps(insight), json.dumps(retired))
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "check", "--bundle", str(bundle)]))
    report = json.loads(capsys.readouterr().out)
    assert (report["present"], [rule["id"] for rule in report["missing"]]) == ([], ["operator-a", "operator-b"])
