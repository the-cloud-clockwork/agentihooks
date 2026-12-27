import json
import os
from typing import Any

import pytest

from scripts import cli_delegates, swarm_key
from scripts.events.record_names import LOGIN_ROOT
from scripts.swarm.keyspace import ROOT
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

RIG = f"{ROOT}:swarm:rig"
FAKE = "AKIA" + "ABCDEFGHIJKLMNOP"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    found = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda: found)
    return found


def answer(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = swarm_key.main([*argv])
    out, err = capsys.readouterr()
    return code, out, err


@pytest.mark.feature("swarm-key-reader")
def test_each_kind_of_key_is_printed_whole_and_counted(client: Any, capsys: pytest.CaptureFixture[str]) -> None:
    client.set(f"{RIG}:handoff:t1", "## Done\nall of it")
    client.set(f"{RIG}:open-outages", '{"at": 1, "records": []}')
    client.hset(f"{RIG}:ready", mapping={"t1": '{"on": "merge"}', "t2": "plain"})
    client.rpush(f"{RIG}:recent", "first", "second")
    client.sadd(f"{RIG}:holders", "master-2@rig", "master@rig")
    client.zadd(f"{RIG}:verdicts", {'["ab", {"kind": "slow"}]': 5})
    client.xadd(f"{RIG}:log", {"owner": "hub-1"}, id="1-1")
    shown: dict[str, Any] = {
        "open-outages": {"at": 1, "records": []},
        "ready": {"t1": {"on": "merge"}, "t2": "plain"},
        "recent": ["first", "second"],
        "holders": ["master-2@rig", "master@rig"],
        "verdicts": [[["ab", {"kind": "slow"}], 5]],
        "log": [["1-1", {"owner": "hub-1"}]],
    }
    assert answer(capsys, f"{RIG}:handoff:t1") == (0, "## Done\nall of it\n", "")
    for name, value in shown.items():
        code, out, err = answer(capsys, f"{RIG}:{name}")
        assert (code, json.loads(out), err) == (0, value, "")
    counts = {"handoff:t1": 17, "ready": 2, "recent": 2, "holders": 2, "verdicts": 1, "log": 1}
    assert {name: int(answer(capsys, f"{RIG}:{name}", "--count")[1]) for name in counts} == counts


@pytest.mark.feature("swarm-key-reader")
def test_one_field_of_a_hash_is_printed_and_measured(client: Any, capsys: pytest.CaptureFixture[str]) -> None:
    client.hset(f"{RIG}:ready", mapping={"t1": '{"on": "merge"}', "t2": "plain"})
    assert answer(capsys, f"{RIG}:ready", "t2") == (0, "plain\n", "")
    assert json.loads(answer(capsys, f"{RIG}:ready", "t1")[1]) == {"on": "merge"}
    assert answer(capsys, f"{RIG}:ready", "t2", "--count") == (0, "5\n", "")


@pytest.mark.feature("swarm-key-reader")
def test_the_life_of_a_key_is_in_milliseconds(client: Any, capsys: pytest.CaptureFixture[str]) -> None:
    client.set(f"{RIG}:tick-lock", "held", px=60_000)
    client.set(f"{RIG}:kept", "held")
    assert 0 < int(answer(capsys, f"{RIG}:tick-lock", "--life")[1]) <= 60_000
    assert answer(capsys, f"{RIG}:kept", "--life") == (0, "-1\n", "")


@pytest.mark.feature("swarm-key-reader")
@pytest.mark.parametrize("asked", [[], ["--count"], ["--life"]])
def test_a_key_or_a_field_that_is_not_there_ends_with_one(
    client: Any, capsys: pytest.CaptureFixture[str], asked: list[str]
) -> None:
    client.hset(f"{RIG}:ready", "t1", "x")
    for named in ([f"{RIG}:gone"], [f"{RIG}:ready", "t9"]):
        assert answer(capsys, *named, *asked) == (1, "", f"swarm-key: nothing is kept under {' '.join(named)}\n")


@pytest.mark.feature("swarm-key-reader")
def test_a_field_of_a_key_without_fields_is_refused(client: Any, capsys: pytest.CaptureFixture[str]) -> None:
    client.set(f"{RIG}:text", "x")
    assert answer(capsys, f"{RIG}:text", "one") == (2, "", f"swarm-key: {RIG}:text is a string and has no fields\n")


@pytest.mark.feature("swarm-key-reader")
@pytest.mark.parametrize("asked", [[], ["--count"], ["--life"]])
@pytest.mark.parametrize(
    "key",
    [
        f"{LOGIN_ROOT}:members",
        "other-hive:ledger:rig",
        f"{ROOT}:state:hive-credentials:current",
        f"{RIG}:agent-token:engineer@a1b2c3-0001",
        f"{ROOT}:github_secret",
        f"{RIG}:apitoken",
        "api_key",
    ],
    ids=["login root", "other login root", "login bucket", "agent token", "secret", "one word", "no root"],
)
def test_a_key_named_for_a_login_is_refused_before_the_store_is_asked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], key: str, asked: list[str]
) -> None:
    def opened() -> Any:
        raise AssertionError("the store was asked")

    monkeypatch.setattr("scripts.swarm.store.redis_client", opened)
    assert answer(capsys, key, *asked) == (2, "", f"swarm-key: refused, {key} holds a credential or a token\n")


@pytest.mark.feature("swarm-key-reader")
@pytest.mark.parametrize(
    "value",
    [
        f"key {FAKE}",
        json.dumps({"env": [{"note": FAKE}]}),
        json.dumps({"held": json.dumps({"note": FAKE})}),
        "SU" + "A2" * 28,
        "SA" + "A2" * 28,
    ],
)
def test_a_key_whose_content_holds_a_credential_is_refused(
    client: Any, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    client.set(f"{RIG}:note", value)
    client.hset(f"{RIG}:notes", "one", value)
    for named in ([f"{RIG}:note"], [f"{RIG}:notes"], [f"{RIG}:notes", "one"]):
        assert answer(capsys, *named) == (2, "", f"swarm-key: refused, {named[0]} holds a credential or a token\n")


@pytest.mark.feature("swarm-key-reader")
def test_what_a_private_name_holds_is_hidden_and_the_rest_is_shown(
    client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    client.set(f"{RIG}:tick-lock", '{"token": "ab12", "pid": 7, "tokens": 40}')
    client.hset(f"{RIG}:launch", mapping={"accessToken": "ab12", "env": '{"credentials": {"value": "ab12"}}'})
    client.hset(f"{RIG}:launch", "Authorization", "Bearer ab12")
    assert json.loads(answer(capsys, f"{RIG}:tick-lock")[1]) == {"token": "[hidden]", "pid": 7, "tokens": 40}
    assert json.loads(answer(capsys, f"{RIG}:launch")[1]) == {
        "accessToken": "[hidden]",
        "env": {"credentials": "[hidden]"},
        "Authorization": "[hidden]",
    }
    assert answer(capsys, f"{RIG}:launch", "accessToken") == (0, "[hidden]\n", "")


@pytest.mark.feature("swarm-key-reader")
def test_a_task_named_after_a_token_is_still_read(client: Any, capsys: pytest.CaptureFixture[str]) -> None:
    client.hset(f"{RIG}:started-lives", "t-fix-token", "2")
    client.set(f"{RIG}:handoff:t-fix-token", "text")
    assert json.loads(answer(capsys, f"{RIG}:started-lives")[1]) == {"t-fix-token": "2"}
    assert answer(capsys, f"{RIG}:handoff:t-fix-token") == (0, "text\n", "")


@pytest.mark.feature("swarm-key-reader")
def test_no_read_writes_a_key_or_makes_a_store(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    client.set(f"{RIG}:text", "x", px=60_000)
    client.hset(f"{RIG}:ready", "t1", "x")
    before = {key: client.dump(key) for key in client.keys("*")}
    sent: set[str] = set()
    client.server.on_command = lambda name, *_: sent.add(name)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE_CREATE", "1")
    for asked in ([], ["--count"], ["--life"]):
        answer(capsys, f"{RIG}:text", *asked)
        answer(capsys, f"{RIG}:ready", "t1", *asked)
        answer(capsys, f"{RIG}:gone", *asked)
    client.server.on_command = None
    assert sent == {"TYPE", "GET", "STRLEN", "PTTL", "HEXISTS", "HGET", "HSTRLEN"}
    assert {key: client.dump(key) for key in client.keys("*")} == before
    assert os.environ["AGENTIHOOKS_SWARM_STORE_CREATE"] == "0"


@pytest.mark.feature("swarm-key-reader")
def test_a_store_that_does_not_answer_ends_with_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.storage.errors import StoreGone

    def lost() -> Any:
        raise StoreGone("no server")

    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE_CREATE", "0")
    monkeypatch.setattr("scripts.swarm.store.redis_client", lost)
    assert answer(capsys, f"{RIG}:text") == (2, "", "swarm-key: the store did not answer: no server\n")


@pytest.mark.feature("swarm-key-reader")
def test_the_command_is_delegated() -> None:
    assert cli_delegates.delegated_cli(["swarm-key"]) is swarm_key.main


@pytest.mark.feature("swarm-key-reader")
def test_the_registered_fresh_check_fails_once_the_command_shows_or_refuses_too_much(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import swarm_key_reads
    from scripts.swarm import fresh_proof

    monkeypatch.setenv("AGENTIHOOKS_SWARM_STORE_CREATE", "1")
    check = fresh_proof.CHECKS["swarm-key-reads"]
    assert check is swarm_key_reads.read
    assert check() is True
    assert os.environ["AGENTIHOOKS_SWARM_STORE_CREATE"] == "1"
    with monkeypatch.context() as broken:
        broken.setattr(swarm_key, "opened", lambda value, name="": value)
        assert check() is False
    with monkeypatch.context() as broken:
        broken.setattr(swarm_key.secrets, "redact", lambda text, mode: text)
        assert check() is False
    with monkeypatch.context() as broken:
        broken.setattr(swarm_key, "private", lambda key: True)
        assert check() is False
    monkeypatch.delitem(cli_delegates.DELEGATED_CLIS, "swarm-key")
    assert check() is False
