import json

import pytest

from scripts.inbox import cli
from scripts.inbox.addresses import check_address
from scripts.inbox.store import InboxError, InboxStore

pytestmark = pytest.mark.unit


@pytest.fixture
def inbox(monkeypatch):
    from tests.store_double import StoreDouble

    store = InboxStore(StoreDouble())
    store.names.adopt("crew", "123456", "crew", "repo")
    sender = store.names.next("crew", "eng")
    master = store.names.next("crew", "master")
    store.seats.occupy("eng-1@crew", sender, 1)
    store.seats.occupy("master@crew", master, 1)
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", sender)
    return store


@pytest.mark.feature("inbox-addresses")
def test_unknown_destination_is_refused_with_sender_swarm_addresses_and_nothing_stored(inbox, capsys):
    before = sorted(inbox.redis.keys())
    assert cli.main(["send", "swarm", "status"]) == 1
    error = capsys.readouterr().err
    assert "unknown inbox address swarm" in error
    for address in ("engineer@123456-0001", "master@123456-0001", "eng-1@crew", "master@crew", "operator"):
        assert address in error
    assert sorted(inbox.redis.keys()) == before


def test_reply_to_unknown_sender_is_refused_without_closing_or_storing(inbox, capsys):
    sender = "engineer@123456-0001"
    item = inbox.send("missing-sender", sender, "question")
    before = sorted(inbox.redis.keys())
    assert cli.main(["reply", item.id, "answer"]) == 1
    assert "unknown inbox address missing-sender" in capsys.readouterr().err
    assert inbox.get(item.id).state == "pending"
    assert sorted(inbox.redis.keys()) == before


@pytest.mark.parametrize(
    "address", ["master@123456-0001", "master@crew", "eng-2@crew", "operator", "bob", "session-bob", "old-master"]
)
@pytest.mark.feature("inbox-addresses")
def test_real_names_seats_operator_and_session_ids_still_accept_messages(inbox, monkeypatch, capsys, address):
    from scripts.inbox import addresses

    inbox.seats.occupy("eng-2@crew", "", 1)
    inbox.names.alias("old-master", "master@123456-0001")
    monkeypatch.setattr(addresses, "get_active_sessions", lambda **kwargs: {"session-bob": {"name": "bob"}})
    assert cli.main(["send", address, "hello"]) == 0
    result = json.loads(capsys.readouterr().out)
    routed = {"old-master": "master@crew", "master@123456-0001": "master@crew", "operator": "master@crew"}
    assert result["to"] == routed.get(address, address)
    assert inbox.get(result["id"]).state == "pending"


@pytest.mark.parametrize("address", ["eng-99@crew", "master@missing", "engineer@123456-9999"])
def test_an_address_shape_alone_is_not_registration(inbox, capsys, address):
    before = sorted(inbox.redis.keys())
    assert cli.main(["send", address, "hello"]) == 1
    assert "unknown inbox address" in capsys.readouterr().err
    assert sorted(inbox.redis.keys()) == before


def test_suggestions_include_only_the_senders_swarm(inbox, capsys):
    inbox.names.adopt("other", "654321", "other", "repo")
    inbox.names.next("other", "eng")
    inbox.seats.occupy("master@other", "outsider", 1)
    assert cli.main(["send", "swarm", "hello"]) == 1
    error = capsys.readouterr().err
    assert "master@crew" in error
    assert "master@other" not in error
    assert "engineer@654321-0001" not in error


@pytest.mark.feature("inbox-addresses")
def test_the_valid_address_list_is_unchanged_for_a_fixed_store(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **kwargs: {})
    inbox.seats.occupy("eng-2@crew", "engineer@123456-0001", 2)
    inbox.names.adopt("other", "654321", "other", "repo")
    inbox.seats.occupy("eng-1@other", inbox.names.next("other", "eng"), 3)
    assert cli.main(["send", "nobody", "hello"]) == 1
    listed = "eng-1@crew, eng-2@crew, engineer@123456-0001, master@123456-0001, master@crew, operator"
    assert capsys.readouterr().err.strip().endswith(f"unknown inbox address nobody; valid addresses: {listed}")


@pytest.mark.feature("inbox-addresses")
def test_a_refusal_lists_the_seat_holders_and_never_reads_every_minted_name(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.naming import NameRegistry

    monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **kwargs: {})
    minted = inbox.names.next("crew", "eng")
    monkeypatch.setattr(NameRegistry, "names", lambda *_: pytest.fail("the refusal read every minted name"))
    with pytest.raises(InboxError) as refused:
        check_address(inbox, "engineer@123456-0001", "eng-9@crew")
    listed = "eng-1@crew, engineer@123456-0001, master@123456-0001, master@crew, operator"
    assert str(refused.value) == f"unknown inbox address eng-9@crew; valid addresses: {listed}"
    assert minted not in str(refused.value)


def _check_commands(inbox: InboxStore, calls: list[str]) -> list[str]:
    calls.clear()
    with pytest.raises(InboxError, match="unknown inbox address nobody"):
        check_address(inbox, "engineer@123456-0001", "nobody")
    return list(calls)


@pytest.mark.feature("inbox-addresses")
def test_an_unknown_address_check_issues_no_scan_and_the_same_redis_calls_at_any_keyspace_size(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **kwargs: {})
    inbox.redis.mset({f"filler:{n}": "x" for n in range(20)})
    calls: list[str] = []
    inbox.redis.server.on_command = lambda *command: calls.append(str(command[0]))
    _check_commands(inbox, calls)
    few = _check_commands(inbox, calls)
    inbox.redis.mset({f"filler:{n}": "x" for n in range(20, 2000)})
    many = _check_commands(inbox, calls)
    assert few
    assert "SCAN" not in few + many
    assert many == few


def test_reply_to_a_registered_sender_still_closes_the_original(inbox, capsys):
    item = inbox.send("master@123456-0001", "engineer@123456-0001", "question")
    assert cli.main(["reply", item.id, "answer"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["to"] == "master@crew"
    assert inbox.get(item.id).state == "done"


@pytest.mark.parametrize("seat", ["master@crew", "master-2@crew"])
@pytest.mark.parametrize("operation", ["send", "reply"])
def test_master_name_without_registry_entry_routes_to_occupied_seat(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], seat: str, operation: str
) -> None:
    master = "master@123456-0099"
    worker = "engineer@123456-0001"
    inbox.seats.occupy(seat, master, 2)
    monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **kwargs: {})
    assert not inbox.names.entry(master)
    original = inbox.send(master, worker, "question")
    args = ["reply", original.id, "answer"] if operation == "reply" else ["send", master, "answer"]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    answer = inbox.get(result["id"])
    assert result["to"] == seat
    assert (answer.sender, answer.address, answer.text) == (worker, seat, "answer")
    assert [item.id for item in inbox.inbox(seat)] == [answer.id]
    assert inbox.get(original.id).state == ("done" if operation == "reply" else "pending")


def test_replaced_master_without_registration_is_still_refused(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    master = "master@123456-0099"
    inbox.seats.occupy("master@crew", master, 2)
    inbox.seats.occupy("master@crew", "master@123456-0100", 3)
    monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **kwargs: {})
    assert cli.main(["send", master, "answer"]) == 1
    assert "unknown inbox address" in capsys.readouterr().err
    assert not inbox.inbox("master@crew")


@pytest.fixture
def hive_inbox(inbox: InboxStore, monkeypatch: pytest.MonkeyPatch) -> InboxStore:
    from scripts.hive import headroom, hive_state, scope
    from scripts.inbox import addresses

    store = InboxStore(inbox.redis, world="hive-three")
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setattr(scope, "member", lambda: "hive-three")
    monkeypatch.setattr(addresses, "get_active_sessions", lambda **kwargs: {})
    monkeypatch.setattr(addresses, "now_ms", lambda: 100_000, raising=False)
    monkeypatch.setattr(hive_state, "index", lambda client: ["hive-three", "workstation"])
    store.redis.set(
        headroom.key("workstation"),
        json.dumps({"measured_at": 100_000, "sessions": {"codex": ["context-session"], "claude": ["other-session"]}}),
    )
    return store


@pytest.mark.feature("inbox-addresses")
@pytest.mark.parametrize("operation", ["send", "reply"])
@pytest.mark.parametrize("address", ["context-session", "other-session"])
def test_hive_can_send_and_reply_to_a_fresh_second_host_session_name(
    hive_inbox: InboxStore, capsys: pytest.CaptureFixture[str], operation: str, address: str
) -> None:
    original = hive_inbox.send(address, "engineer@123456-0001", "question") if operation == "reply" else None
    args = ["reply", original.id, "answer"] if original else ["send", address, "hello"]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["to"] == address
    answer = hive_inbox.get(result["id"])
    assert answer.address == address
    assert answer.sender == "engineer@123456-0001"
    if original:
        assert hive_inbox.get(original.id).state == "done"


@pytest.mark.feature("inbox-addresses")
@pytest.mark.parametrize("operation", ["send", "reply"])
@pytest.mark.parametrize("reading", ["missing", "stale", "unknown"])
def test_hive_refuses_session_names_without_fresh_second_host_evidence(
    hive_inbox: InboxStore, capsys: pytest.CaptureFixture[str], operation: str, reading: str
) -> None:
    from scripts.hive import headroom

    if reading == "missing":
        hive_inbox.redis.delete(headroom.key("workstation"))
    elif reading == "stale":
        hive_inbox.redis.set(
            headroom.key("workstation"),
            json.dumps({"measured_at": 69_999, "sessions": {"codex": ["context-session"]}}),
        )
    address = "truly-unknown" if reading == "unknown" else "context-session"
    original = hive_inbox.send(address, "engineer@123456-0001", "question") if operation == "reply" else None
    before = sorted(hive_inbox.redis.keys())
    args = ["reply", original.id, "answer"] if original else ["send", address, "hello"]
    assert cli.main(args) == 1
    assert f"unknown inbox address {address}" in capsys.readouterr().err
    assert sorted(hive_inbox.redis.keys()) == before
    if original:
        assert hive_inbox.get(original.id).state == "pending"


@pytest.mark.feature("hive-answers-unnamed-session")
def test_hive_reply_reaches_a_second_host_session_known_by_its_id_and_an_empty_address_is_refused(
    hive_inbox: InboxStore, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import headroom

    reading = {"measured_at": 100_000, "sessions": {"claude": [""]}, "addresses": ["session-id"]}
    hive_inbox.redis.set(headroom.key("workstation"), json.dumps(reading))
    original = hive_inbox.send("session-id", "engineer@123456-0001", "question")

    assert cli.main(["reply", original.id, "answer"]) == 0
    answer = hive_inbox.get(json.loads(capsys.readouterr().out)["id"])
    assert (answer.address, answer.text) == ("session-id", "answer")
    assert hive_inbox.get(original.id).state == "done"
    with pytest.raises(InboxError, match="unknown inbox address"):
        check_address(hive_inbox, "engineer@123456-0001", "")


@pytest.mark.feature("inbox-addresses")
@pytest.mark.parametrize("address", ["master@crew", "local-session", "nobody"])
def test_shared_session_lookup_is_skipped_for_known_addresses_and_nonmember_callers(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    from scripts.hive import hive_state, scope
    from scripts.inbox import addresses

    def unexpected_index(client: object) -> list[str]:
        pytest.fail("address validation read other hosts unnecessarily")

    monkeypatch.setattr(hive_state, "index", unexpected_index)
    monkeypatch.setattr(scope, "member", lambda: "" if address == "nobody" else "hive-three")
    monkeypatch.setattr(addresses, "get_active_sessions", lambda **kwargs: {"local-session": {"name": "local"}})
    if address == "nobody":
        with pytest.raises(InboxError, match="unknown inbox address nobody"):
            check_address(inbox, "engineer@123456-0001", address)
    else:
        check_address(inbox, "engineer@123456-0001", address)
