"""A stopped NATS server leaves the group only when nothing speaks against it, and each reason is named."""

import asyncio
import json
from collections.abc import Callable, Mapping
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events import nkey
from scripts.feature_checks import server_removal_count
from scripts.hive import account_push, auth, cli, nats_grant, nats_trust, server_removal
from scripts.hive.server_removal import Asked, Backup, Reading
from scripts.swarm import fresh_proof

GONE = "swarm-nats-0"
KEPT = ("swarm-nats-1", "swarm-nats-2", "swarm-nats-3")
NOON = datetime(2026, 12, 27, 12, 0, tzinfo=UTC).timestamp()
HOURLY = Backup("records-backup", "7 * * * *")
ASKED = Asked(GONE, KEPT, (HOURLY,))
SIGNER = nats_grant.Signer(nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT), "", "nats://x", "")
VALUES = """
config: {cluster: {replicas: 3}}
statefulSet: {merge: {spec: {ordinals: {start: 1}}}}
"""


def member(server: str, **told: Any) -> dict[str, Any]:
    return {"name": server, "peer": server_removal.member_id(server), "current": True, "active": 0, **told}


def cluster(leader: str, *others: str) -> dict[str, Any]:
    return {"leader": leader, "replicas": [member(name) for name in others]}


def level() -> Reading:
    """Three servers that run with one stream and one consumer on each, and a fourth one that is stopped."""
    one, two, three = KEPT
    stopped = member(GONE, current=False, offline=True)
    meta = {**cluster(two, one, three), "cluster_size": 4, "quorum_needed": 3}
    meta["replicas"].append(stopped)
    consumer = {"name": "reader", "cluster": cluster(three, one, two)}
    stream = {"name": "KV_names", "cluster": cluster(one, two, three), "consumer_detail": [consumer]}
    status = {"meta_cluster": meta, "account_details": [{"id": "A", "stream_detail": [stream]}]}
    return Reading(
        answered={*KEPT},
        status={name: deepcopy(status) for name in KEPT},
        connections={name: {"connections": [{"name": "hub", "authorized_user": "U"}]} for name in KEPT},
    )


def refused(reading: Reading, asked: Asked = ASKED, now: float = NOON) -> list[str]:
    return server_removal.refusals(asked, reading, SIGNER, now)


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_nothing_speaks_against_a_stopped_server_that_nothing_names() -> None:
    assert refused(level()) == []


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_a_stopped_server_leaves_a_group_of_five_though_the_fourth_one_holds_no_copy() -> None:
    reading, fourth = level(), "swarm-nats-4"
    for status in reading.status.values():
        status["meta_cluster"]["replicas"].append(member(fourth))
        status["meta_cluster"]["cluster_size"] = 5
    reading.status[fourth] = {"meta_cluster": deepcopy(_meta(reading)), "account_details": []}
    reading.answered.add(fourth)
    assert refused(reading, Asked(GONE, (*KEPT, fourth), (HOURLY,))) == []


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize(("fewest", "holds"), [(3, True), (4, False), (2, False)])
def test_the_session_check_holds_only_while_three_servers_are_the_fewest(
    monkeypatch: pytest.MonkeyPatch, fewest: int, holds: bool
) -> None:
    check = fresh_proof.CHECKS["stopped-server-leaves-four"]
    assert check is server_removal_count.at_least_three
    monkeypatch.setattr(server_removal, "LEFT", fewest)
    assert check() is holds


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_the_member_id_is_the_one_the_servers_use() -> None:
    assert server_removal.member_id("agentihooks-swarm-nats-3") == "rNZzOpmy"
    assert server_removal.member_id("agentihooks-swarm-nats-0") == "z3cjiUbB"


def _meta(reading: Reading, name: str = "swarm-nats-2") -> dict[str, Any]:
    return reading.status[name]["meta_cluster"]


def _stream(reading: Reading, name: str = "swarm-nats-1") -> dict[str, Any]:
    return reading.status[name]["account_details"][0]["stream_detail"][0]


def _answers(reading: Reading) -> None:
    reading.answered.add(GONE)


def _stranger(reading: Reading) -> None:
    reading.answered.add("swarm-nats-4")


def _online(reading: Reading) -> None:
    _meta(reading)["replicas"][-1].pop("offline")


def _still_current(reading: Reading) -> None:
    _meta(reading)["replicas"][-1]["current"] = True


def _number_alone(reading: Reading) -> None:
    unknown = f"Server name unknown at this time (peerID: {server_removal.member_id(GONE)})"
    _meta(reading)["replicas"][-1]["name"] = unknown


def _number_of_another(reading: Reading) -> None:
    _meta(reading)["replicas"][-1]["name"] = "swarm-nats-9"


def _another_number(reading: Reading) -> None:
    _meta(reading)["replicas"][-1] |= {"name": GONE, "peer": "AAAAAAAA"}


def _other_way_of_numbers(reading: Reading) -> None:
    _meta(reading)["replicas"][0]["peer"] = "AAAAAAAA"


def _no_member(reading: Reading) -> None:
    _meta(reading)["replicas"].pop()
    _meta(reading)["cluster_size"] = 3


def _another_size(reading: Reading) -> None:
    _meta(reading)["cluster_size"] = 5


def _split(reading: Reading) -> None:
    _meta(reading, "swarm-nats-1")["leader"] = "swarm-nats-1"


def _leads(reading: Reading) -> None:
    for name in KEPT:
        _meta(reading, name)["leader"] = GONE


def _behind(reading: Reading) -> None:
    _meta(reading)["replicas"][0]["current"] = False


def _down(reading: Reading) -> None:
    _meta(reading)["replicas"][0]["offline"] = True


def _copy_there(reading: Reading) -> None:
    _stream(reading)["cluster"]["replicas"][0] = member(GONE, name="Server name unknown at this time")


def _reader_there(reading: Reading) -> None:
    _stream(reading)["consumer_detail"][0]["cluster"]["replicas"].append(member(GONE))


def _moves_there(reading: Reading) -> None:
    _stream(reading)["cluster"]["desired"] = {"replicas": [member(GONE)]}


def _copy_behind(reading: Reading) -> None:
    _stream(reading)["cluster"]["replicas"][0]["current"] = False


def _copy_absent(reading: Reading) -> None:
    reading.status["swarm-nats-3"]["account_details"] = []


def _no_leader(reading: Reading) -> None:
    for name in KEPT:
        _stream(reading, name)["cluster"]["leader"] = ""


def _not_applied(reading: Reading) -> None:
    reading.behind.add("S-R3F-x on swarm-nats-1")


def _only_there(reading: Reading) -> None:
    reading.unheld.append("no running server holds the stream KV_old")


def _silent(reading: Reading) -> None:
    reading.missing.append("swarm-nats-1 does not answer about its streams")


def _backup_by_name(reading: Reading) -> None:
    reading.connections["swarm-nats-3"]["connections"].append({"name": "records-backup"})


def _backup_by_login(reading: Reading) -> None:
    user = nats_trust.service_user(SIGNER.account, "records-backup").public
    reading.connections["swarm-nats-1"]["connections"].append({"authorized_user": user})


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize(
    ("change", "why"),
    [
        (_answers, [f"{GONE} answers"]),
        (_stranger, ["swarm-nats-4 runs and is not in the values file"]),
        (_online, [f"the group does not show {GONE} as stopped"]),
        (_still_current, [f"the group does not show {GONE} as stopped"]),
        (
            _number_alone,
            [
                f"the group knows {GONE} by its number {server_removal.member_id(GONE)} alone: "
                "swarm-nats-2 restarted since that server ran"
            ],
        ),
        (
            _number_of_another,
            [f"the group gives the number {server_removal.member_id(GONE)} to swarm-nats-9, not to {GONE}"],
        ),
        (
            _another_number,
            [
                f"the group knows {GONE} by another number than {server_removal.member_id(GONE)}",
                f"{GONE} is no member of the group",
                f"the group would not be {', '.join(KEPT)} afterwards",
                f"{GONE} is not current in the group",
            ],
        ),
        (_other_way_of_numbers, [f"the group would not be {', '.join(KEPT)} afterwards"]),
        (_no_member, [f"{GONE} is no member of the group", f"the group would not be {', '.join(KEPT)} afterwards"]),
        (_another_size, [f"the group would not be {', '.join(KEPT)} afterwards"]),
        (_split, ["the running servers do not name one of them as the group's leader"]),
        (_leads, [f"{GONE} leads the group"]),
        (_behind, ["swarm-nats-1 is not current in the group"]),
        (_down, ["swarm-nats-1 is not current in the group"]),
        (_copy_there, [f"the stream KV_names names {GONE}", "the stream KV_names has a copy that is not level"]),
        (_reader_there, [f"the consumer reader of KV_names names {GONE}"]),
        (_moves_there, [f"the stream KV_names names {GONE}", "the stream KV_names is moving"]),
        (_copy_behind, ["the stream KV_names has a copy that is not level"]),
        (
            _copy_absent,
            [
                "the stream KV_names has a copy that is not level",
                "the consumer reader of KV_names has no leader",
            ],
        ),
        (_no_leader, ["the stream KV_names has no leader"]),
        (_not_applied, ["S-R3F-x on swarm-nats-1 is not applied as far as it is agreed"]),
        (_only_there, ["no running server holds the stream KV_old"]),
        (_silent, ["swarm-nats-1 does not answer about its streams"]),
        (_backup_by_name, ["the backup records-backup runs"]),
        (_backup_by_login, ["the backup records-backup runs"]),
    ],
)
def test_each_reason_is_named(change: Callable[[Reading], None], why: list[str]) -> None:
    reading = level()
    change(reading)
    assert refused(reading) == why


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize(
    ("asked", "why"),
    [
        (Asked("swarm-nats-1", KEPT, (HOURLY,)), "swarm-nats-1 is one of the servers the values file runs"),
        (Asked(GONE, KEPT[:2], (HOURLY,)), "2 servers would be left, fewer than 3"),
        (Asked(GONE, KEPT, ()), "no backup is named, so none can be ruled out"),
    ],
)
def test_what_was_asked_is_held_to_the_values_file_and_the_backups(asked: Asked, why: str) -> None:
    assert why in refused(level(), asked)


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize(("minute", "starts"), [(5, False), (6, True), (7, True), (11, True), (12, False), (40, False)])
def test_a_backup_that_starts_about_now_speaks_against_it(minute: int, starts: bool) -> None:
    found = refused(level(), now=NOON + minute * 60 + 1)
    assert found == (["the backup records-backup starts about now"] if starts else [])


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize(
    ("name", "seen"),
    [
        ("records.py@agentihooks-swarm-records-backup", True),
        ("records.py@agentihooks-swarm-records-backup-29979187-frl7r", True),
        ("other.py@agentihooks-swarm-records-backup-29979187-frl7r", False),
        ("records.py@agentihooks-swarm-records-backup-extra-29979187-frl7r", False),
        ("records.py@agentihooks-swarm-records-backupmore-29979187-frl7r", False),
        ("recordsXpy@agentihooks-swarm-records-backup-29979187-frl7r", False),
        ("records.py@agentihooks-swarm-records-backup-29979187", False),
        ("records.py@agentihooks-swarm-records-backup-29979187-frl7r-extra", False),
    ],
)
def test_a_records_backup_pod_is_seen_only_for_its_program_and_cron_job(name: str, seen: bool) -> None:
    backup = server_removal.Backup("records.py@agentihooks-swarm-records-backup", "7 * * * *")
    reading = level()
    reading.connections[KEPT[0]]["connections"].append({"name": name, "authorized_user": "hub"})
    assert refused(reading, Asked(GONE, KEPT, (backup,)), now=NOON + 40 * 60) == (
        [f"the backup {backup.name} runs"] if seen else []
    )


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize(
    ("backup", "connection"),
    [
        ("records-backup", {"name": "records-backup-29979187-frl7r"}),
        (
            "records.py@agentihooks-swarm-records-backup",
            {"authorized_user": "records.py@agentihooks-swarm-records-backup-29979187-frl7r"},
        ),
        ("records.py@agentihooks-swarm-records-backup", {}),
    ],
)
def test_backup_pod_matching_does_not_extend_plain_names_or_service_users(
    backup: str, connection: dict[str, str]
) -> None:
    reading = level()
    reading.connections[KEPT[0]]["connections"].append(connection)
    asked = Asked(GONE, KEPT, (server_removal.Backup(backup, "7 * * * *"),))
    assert refused(reading, asked, now=NOON + 40 * 60) == []


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_the_records_backup_fresh_check_detects_a_missing_connection_match(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.registered.records_backup_blocks_removal import check

    assert check()
    monkeypatch.setattr(server_removal, "_backups", lambda *args: iter(()))
    assert not check()


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_a_schedule_that_cannot_be_read_is_an_error() -> None:
    with pytest.raises(auth.HiveError, match="the schedule of the backup b is not one of five fields: hourly"):
        server_removal.starting(Backup("b", "hourly"), NOON)


def _files(folder: Path, values: str = VALUES, released: str = VALUES) -> tuple[Path, Path]:
    paths = folder / "dev.yaml", folder / "main.yaml"
    for path, text in zip(paths, (values, released)):
        path.write_text(text)
    return paths


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_the_values_file_names_the_servers_that_stay(memory_path: Path) -> None:
    assert server_removal.kept(GONE, *_files(memory_path)) == KEPT
    first = "config: {cluster: {replicas: 2}}\nstatefulSet: {merge: {spec: {}}}\n"
    assert server_removal.kept(GONE, *_files(memory_path, first, first)) == ("swarm-nats-0", "swarm-nats-1")


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize(
    ("name", "values", "released", "why"),
    [
        (GONE, VALUES, VALUES.replace("3", "4"), "differ, so a change of the servers is not released yet"),
        ("zero", VALUES, VALUES, "zero is no server's name; it ends in its number"),
        (GONE, "config: {}", "config: {}", r"does not say which servers run \(KeyError\)"),
        (GONE, "- a", "- a", r"does not say which servers run \(TypeError\)"),
    ],
)
def test_a_values_file_that_does_not_settle_it_is_refused(
    memory_path: Path, name: str, values: str, released: str, why: str
) -> None:
    with pytest.raises(auth.HiveError, match=why):
        server_removal.kept(name, *_files(memory_path, values, released))


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_the_command_hands_on_what_was_asked_and_needs_a_signer(
    memory_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[Asked, str]] = []

    def run(signer: nats_grant.Signer, one: Asked, confirm: str) -> str:
        asked.append((one, confirm))
        return "done"

    dev, main = _files(memory_path)
    monkeypatch.setattr(server_removal, "run", run)
    signers = iter([SIGNER, SIGNER, None])

    def signer(environ: Mapping[str, str]) -> nats_grant.Signer | None:
        return next(signers)

    monkeypatch.setattr(nats_grant, "from_environ", signer)
    call = ["nats-remove-server", GONE, "--values", str(dev), "--released", str(main)]
    backup = ["--backup", HOURLY.name, HOURLY.schedule]
    assert cli.main([*call, *backup]) == 0
    assert cli.main([*call, *backup, "--confirm", GONE]) == 0
    assert asked == [(ASKED, ""), (ASKED, GONE)]
    assert capsys.readouterr().out == "done\ndone\n"
    with pytest.raises(SystemExit):
        cli.main(call)
    assert "--backup" in capsys.readouterr().err
    assert cli.main([*call, *backup]) == 1
    assert "must name the hub NATS signer" in capsys.readouterr().err


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
def test_another_name_given_the_second_time_asks_no_server() -> None:
    with pytest.raises(auth.HiveError, match="^--confirm names swarm-nats-1, not swarm-nats-0$"):
        server_removal.run(SIGNER, ASKED, "swarm-nats-1")


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize("change", [_split, _leads])
def test_a_group_that_no_staying_server_leads_for_all_is_shown_as_such(change: Callable[[Reading], None]) -> None:
    reading = level()
    change(reading)
    nobody_leads = "the group: none of the servers that stay is named as its leader by all of them"
    assert server_removal.shown(ASKED, reading) == nobody_leads


@pytest.mark.feature("a-stopped-nats-server-leaves-the-group")
@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (TimeoutError(), "TimeoutError"),
        ({"error": {"code": 503, "description": "no leader"}}, "STREAM.NAMES is refused: no leader"),
    ],
)
def test_names_that_cannot_be_read_are_missing_and_the_rest_is_read(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any] | TimeoutError, why: str
) -> None:
    held = level()

    async def ask(client: Any, subject: str, payload: bytes, done: Callable[[Any], bool], until: float) -> None:
        for name in KEPT:
            data = held.status[name] if subject == server_removal.STATUS else {}
            done({"server": {"name": name}, "data": data})

    async def request(subject: str, payload: bytes, timeout: float) -> SimpleNamespace:
        if isinstance(answer, TimeoutError):
            raise answer
        return SimpleNamespace(data=json.dumps(answer).encode())

    monkeypatch.setattr(account_push, "ask", ask)
    reader = server_removal.Reader(None, SimpleNamespace(request=request), SIGNER, ASKED)
    reading = asyncio.run(reader.read(server_removal.FIRST_S))
    assert reading.missing == [f"the names of the streams and consumers cannot be read ({why})"]
    assert reading.status == held.status
    assert reading.answered == {*KEPT}
