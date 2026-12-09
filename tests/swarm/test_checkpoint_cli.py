import json

import pytest

from scripts.swarm.store import AgentRecord
from tests.swarm.test_cli import env, run  # noqa: F401

pytestmark = pytest.mark.unit


def _master(store, name="master@a1b2c3-0001"):
    store.put_agent("sw", AgentRecord(name, "master", "t1", seat="master@sw"))
    return name


def test_checkpoint_add_is_the_master_or_operators_only(env, capsys):  # noqa: F811
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    store.put_agent("sw", AgentRecord("engineer@323133-0001", "eng", "t1", seat="eng-1@sw"))
    assert run("sw", "--as", "engineer@323133-0001", "checkpoint", "add", "--asked", "status?") != 0
    assert "only the master or the operator" in capsys.readouterr().err


@pytest.mark.feature("checkpoint-diff-against-previous-checkpoint")
def test_checkpoint_add_list_and_show_round_trip(env, capsys):  # noqa: F811
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    name = _master(store)
    capsys.readouterr()
    assert (
        run(
            "sw",
            "--as",
            name,
            "checkpoint",
            "add",
            "--asked",
            "status?",
            "--decision",
            "ship it",
            "--open",
            "warm writer proof|master",
            "--next",
            "queue the pull request",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"seat": "master@sw", "number": 1}

    assert (
        run(
            "sw",
            "--as",
            name,
            "checkpoint",
            "add",
            "--asked",
            "what changed?",
            "--resolved",
            "warm writer proof|merged pull request 99",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"seat": "master@sw", "number": 2}

    assert run("sw", "checkpoint", "list") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "master@sw\t2\t0\twhat changed?",
        "master@sw\t1\t0\tstatus?",
    ]

    assert run("sw", "checkpoint", "show") == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["number"] == 2 and shown["since"] == 1
    assert shown["newly_resolved"] == [{"text": "warm writer proof", "evidence": "merged pull request 99"}]
    assert shown["decisions_added"] == []


def test_checkpoint_show_since_an_earlier_checkpoint(env, capsys):  # noqa: F811
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    name = _master(store)
    run("sw", "--as", name, "checkpoint", "add", "--asked", "one", "--open", "a|master")
    capsys.readouterr()
    run("sw", "--as", name, "checkpoint", "add", "--asked", "two", "--open", "a|master", "--open", "b|eng-1")
    capsys.readouterr()
    run("sw", "--as", name, "checkpoint", "add", "--asked", "three", "--open", "a|master")
    capsys.readouterr()

    assert run("sw", "checkpoint", "show", "3", "--since", "1") == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["number"] == 3 and shown["since"] == 1
    assert shown["newly_resolved"] == [{"text": "b", "evidence": ""}]
    assert shown["unchanged_open"] == [{"text": "a", "owner": "master"}]


def test_checkpoint_update_appends_to_an_existing_checkpoint(env, capsys):  # noqa: F811
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    name = _master(store)
    run("sw", "--as", name, "checkpoint", "add", "--asked", "status?")
    capsys.readouterr()

    assert run("sw", "--as", name, "checkpoint", "update", "1", "--decision", "ship it") == 0
    assert json.loads(capsys.readouterr().out) == {"seat": "master@sw", "number": 1, "updated": True}
    (entry,) = store.memory.checkpoints("master@sw")
    assert entry["decisions"] == ["ship it"]


def test_checkpoint_resolve_closes_an_open_item_with_evidence(env, capsys):  # noqa: F811
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    name = _master(store)
    run("sw", "--as", name, "checkpoint", "add", "--asked", "status?", "--open", "warm writer proof|master")
    capsys.readouterr()

    assert run("sw", "--as", name, "checkpoint", "resolve", "1", "1", "--evidence", "merged pr 99") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["number"] == 1 and result["item"] == 1
    assert result["resolved"]["evidence"] == "merged pr 99"
