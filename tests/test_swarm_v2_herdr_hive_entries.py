import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.gates.base import Who
from scripts.hive import machine, registry
from scripts.storage.errors import StoreError
from scripts.swarm.store import RedisStore
from scripts.swarm_v2.herdr import operator_setup
from scripts.swarm_v2.herdr.operator_service import Service
from scripts.swarm_v2.herdr.publications import TransportRefused
from tests.test_swarm_v2_herdr_hive_lifecycle import (
    KEY,
    LABEL,
    NOW,
    PODS,
    TARGET,
    Client,
    advance,
    disabled,
    labels,
    recreated,
    setup,
    two_pods,
)

pytestmark = pytest.mark.unit
MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
FIRST, SECOND = PODS


def beat(store: RedisStore, elapsed: int, *members: str, targets: dict[str, str] | None = None) -> None:
    at = NOW + elapsed
    rows = {
        member: {"heartbeat_at": at, "draining": "no", "terminal_target": (targets or {}).get(member, "")}
        for member in members
    }
    registry.beat(store.redis, "hive-three", {"heartbeat_at": at, "beat_at": at, "members": rows})


def passes(service: Service, store: RedisStore | None, start: int, end: int, *members: str, step: int = MINUTE) -> None:
    for elapsed in range(start, end + 1, step):
        advance(service, elapsed)
        if store is not None:
            beat(store, elapsed, *members)
        service.run_pass()


def refuse(service: Service, error: Exception) -> Any:
    answering = service.connect

    def connect() -> RedisStore:
        raise error

    service.connect = connect
    return answering


def drop_command(service: Service, client: Client, root: Path, label: str, monkeypatch: pytest.MonkeyPatch) -> int:
    placement = operator_setup.Placement(root / "swarm-terminal")
    placement.state.parent.mkdir(parents=True, exist_ok=True)
    placement.state.write_text(json.dumps(service.saved()))
    home = service.upkeep.terminal.home
    monkeypatch.setattr(operator_setup.operator_terminal, "client_home", lambda environ: home)
    monkeypatch.setattr(operator_setup, "runner", lambda environ: client)
    return operator_setup.main(["drop-entry", label], {}, Who(), root)


@pytest.mark.feature("dead-hive-leaves-herdr")
@pytest.mark.parametrize("live", [True, False])
def test_an_entry_silent_for_an_hour_is_dropped_and_one_of_59_minutes_stays(tmp_path: Path, live: bool) -> None:
    service, client, store = setup(tmp_path, 0)
    beating = store if live else None

    passes(service, beating, 0, 59 * MINUTE)
    assert labels(client) == ["devbox", LABEL]

    passes(service, beating, HOUR, HOUR)
    assert labels(client) == ["devbox"]
    assert (tmp_path / ".ssh" / "known_hosts").read_text() == f"{KEY}\n"


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_one_answer_starts_the_hour_again(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    passes(service, store, 0, 59 * MINUTE)
    client.reachable = True
    passes(service, store, HOUR, HOUR)
    client.reachable = False

    passes(service, store, 61 * MINUTE, 120 * MINUTE)

    assert labels(client) == ["devbox", LABEL]


@pytest.mark.feature("dead-hive-leaves-herdr")
@pytest.mark.parametrize("error", [TransportRefused("no hub"), StoreError("no hub")])
def test_time_without_the_hub_is_not_counted(tmp_path: Path, error: Exception) -> None:
    service, client, store = setup(tmp_path, 0)
    passes(service, store, 0, 30 * MINUTE)
    answering = refuse(service, error)
    passes(service, None, 31 * MINUTE, 180 * MINUTE)
    service.connect = answering

    passes(service, store, 181 * MINUTE, 210 * MINUTE)
    assert labels(client) == ["devbox", LABEL]

    passes(service, store, 211 * MINUTE, 211 * MINUTE)
    assert labels(client) == ["devbox"]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_a_stopped_check_counts_nothing_and_keeps_the_time_it_had(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    passes(service, store, 0, 30 * MINUTE)
    service = recreated(service, json.loads(json.dumps(service.saved())))

    passes(service, store, 300 * MINUTE, 329 * MINUTE)
    assert labels(client) == ["devbox", LABEL]

    passes(service, store, 330 * MINUTE, 330 * MINUTE)
    assert labels(client) == ["devbox"]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_a_dropped_entry_comes_back_with_its_name_address_and_host_key_once_it_answers(tmp_path: Path) -> None:
    service, client, store = two_pods(tmp_path, 0)
    known = tmp_path / ".ssh" / "known_hosts"
    known.write_text("[10.10.30.207]:2230 ssh-ed25519 fixture\n")
    client.ready.clear()
    client.answers.add(SECOND)
    members = ("worker-0", "worker-1")
    passes(service, store, 0, HOUR, *members)
    assert labels(client) == ["devbox", SECOND]
    known.write_text("")
    service = recreated(service, json.loads(json.dumps(service.saved())))

    passes(service, store, 61 * MINUTE, 70 * MINUTE, *members)
    assert labels(client) == ["devbox", SECOND]
    client.ready.add(PODS[FIRST])
    client.answers.add(FIRST)
    passes(service, store, 71 * MINUTE, 76 * MINUTE, *members)

    back = next(entry for entry in client.machines if entry["label"] == FIRST)
    assert (back["target"], back["session"], back["enabled"]) == (PODS[FIRST], "default", True)
    assert "[10.10.30.207]:2230 ssh-ed25519 fixture" in known.read_text()
    assert client.adds(FIRST) <= 3


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_his_own_machine_is_never_dropped(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    client.machines[1]["enabled"] = False
    client.machines.append({"id": "shaped", "label": "hive-zz99", "target": "ssh://me@mine", "session": "default"})

    passes(service, store, 0, 3 * HOUR)

    assert labels(client) == ["devbox", "hive-zz99"]
    assert not [command for command in client.commands if command[0] == "ssh" and command[5] == "ssh://user@devbox"]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_an_answering_entry_turned_off_by_hand_stays_off(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    client.reachable = True
    passes(service, store, 0, MINUTE)
    client.machines[0]["enabled"] = False

    passes(service, store, 2 * MINUTE, 3 * HOUR)

    assert disabled(client) == [LABEL]
    assert not client.mutating()


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_an_entry_turned_off_by_hand_comes_back_off_after_its_outage(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    client.machines[0]["enabled"] = False
    passes(service, store, 0, HOUR)
    assert labels(client) == ["devbox"]

    client.ready.add(TARGET)
    passes(service, store, 66 * MINUTE, 66 * MINUTE)

    assert disabled(client) == [LABEL]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_an_entry_the_sync_turned_off_before_it_kept_a_record_is_turned_on(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    client.machines[0]["enabled"] = False
    client.ready.add(TARGET)
    older = {key: value for key, value in service.saved().items() if key != "hive_entries"}

    passes(recreated(service, older), store, 0, 0)

    assert disabled(client) == []


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_an_address_that_answers_is_not_dropped_though_herdr_reaches_nothing(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    client.ready.add(TARGET)

    passes(service, store, 0, 2 * HOUR)

    assert LABEL in labels(client)


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_a_hive_moved_into_one_pod_loses_the_entry_of_the_missing_pod_at_its_second_silence(tmp_path: Path) -> None:
    service, client, store = two_pods(tmp_path, 0)
    client.answers.update(PODS)
    passes(service, store, 0, MINUTE, "worker-0", "worker-1")
    client.answers.discard(SECOND)
    client.ready.discard(PODS[SECOND])

    passes(service, store, 2 * MINUTE, 2 * MINUTE, "worker-866d687899-wg4df")
    assert labels(client) == ["devbox", FIRST, SECOND]

    passes(service, store, 3 * MINUTE, 3 * MINUTE, "worker-866d687899-wg4df")
    assert labels(client) == ["devbox", FIRST]
    passes(service, store, 4 * MINUTE, HOUR, "worker-866d687899-wg4df")
    assert client.adds(SECOND) == 0


@pytest.mark.feature("dead-hive-leaves-herdr")
@pytest.mark.parametrize("text", ["{", "[]", '{"hive-jr63": {"target": "x"}}', '{"hive-jr63": 7}'])
def test_an_unreadable_record_of_dropped_entries_is_set_aside_and_the_sync_goes_on(tmp_path: Path, text: str) -> None:
    service, client, store = setup(tmp_path, 0)
    record = service.upkeep.terminal.home.terminals / "dropped-hive-entries.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(text)

    passes(service, store, 0, HOUR)

    assert labels(client) == ["devbox"]
    assert record.with_suffix(".unreadable").read_text() == text


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_a_restarting_pod_of_two_keeps_its_entry(tmp_path: Path) -> None:
    service, client, store = two_pods(tmp_path, 0)
    client.answers.update(PODS)
    passes(service, store, 0, MINUTE, "worker-0", "worker-1")
    client.answers.discard(SECOND)
    client.ready.discard(PODS[SECOND])

    passes(service, store, 2 * MINUTE, 30 * MINUTE, "worker-0")

    assert labels(client) == ["devbox", FIRST, SECOND]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_a_live_hive_without_an_entry_is_added_at_the_address_its_pod_names(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    client.machines.pop(0)
    client.ready.add(TARGET)
    beat(store, 0, "worker-0", targets={"worker-0": TARGET})

    service.run_pass()

    assert labels(client) == ["devbox", LABEL]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_a_live_hive_at_an_address_with_no_trusted_key_is_not_added(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    client.machines.pop(0)
    client.ready.add(PODS[FIRST])
    beat(store, 0, "worker-0", targets={"worker-0": PODS[FIRST]})

    service.run_pass()

    assert labels(client) == ["devbox"]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_a_saved_address_no_list_holds_leaves_the_state_after_an_hour(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, 0)
    service.run_pass()
    client.machines.pop(0)

    passes(service, None, MINUTE, HOUR)
    assert LABEL in service.saved()["hive_machines"]
    passes(service, None, 61 * MINUTE, 61 * MINUTE)

    assert service.saved()["hive_machines"] == {}
    assert service.saved()["hive_entries"]["silent"] == {}
    assert ["ssh-keygen", "-R", "[10.10.30.207]:2225", "-f", str(tmp_path / ".ssh" / "known_hosts")] in client.commands


@pytest.mark.feature("dead-hive-leaves-herdr")
@pytest.mark.parametrize("removed", [True, False])
def test_a_dropped_entry_is_forgotten_with_its_hive_or_after_thirty_days(tmp_path: Path, removed: bool) -> None:
    service, client, store = setup(tmp_path, 0)
    passes(service, None, 0, HOUR)
    assert labels(client) == ["devbox"]
    if removed:
        machine.removal(store.redis, LABEL, "hive removed")
        passes(service, None, 61 * MINUTE, 61 * MINUTE)
    else:
        passes(service, None, HOUR + 30 * DAY, HOUR + 30 * DAY)

    client.ready.add(TARGET)
    passes(service, store, 31 * DAY, 31 * DAY + 10 * MINUTE)

    assert labels(client) == ["devbox"]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_the_command_drops_one_entry_and_the_sync_brings_the_living_one_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    service, client, store = two_pods(tmp_path, 0)
    client.answers.update(PODS)
    passes(service, store, 0, 0, "worker-0", "worker-1")

    assert drop_command(service, client, tmp_path / "home", FIRST, monkeypatch) == 0

    assert labels(client) == ["devbox", SECOND]
    assert f"dropped herdr entry {FIRST}" in capsys.readouterr().out
    record = service.upkeep.terminal.home.terminals / "dropped-hive-entries.json"
    assert json.loads(record.read_text())[FIRST]["target"] == PODS[FIRST]
    passes(service, store, MINUTE, 6 * MINUTE, "worker-0", "worker-1")
    assert labels(client) == ["devbox", FIRST, SECOND]
    assert json.loads(record.read_text()) == {}


@pytest.mark.feature("dead-hive-leaves-herdr")
@pytest.mark.parametrize("label", ["devbox", "hive-zz99", LABEL])
def test_the_command_refuses_what_is_no_hive_entry_of_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, label: str
) -> None:
    service, client, store = setup(tmp_path, 0)
    client.reachable = True
    passes(service, store, 0, 0)
    if label == LABEL:
        client.machines.pop(0)
    before = labels(client)

    assert drop_command(service, client, tmp_path / "home", label, monkeypatch) == 1

    assert labels(client) == before


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_an_entry_herdr_refuses_to_remove_is_not_recorded_as_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, client, store = setup(tmp_path, 0)
    passes(service, store, 0, 59 * MINUTE)

    def refused(command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, "", "refused")

    monkeypatch.setattr(client, "_remove", refused)
    advance(service, HOUR)
    beat(store, HOUR)
    report = service.run_pass()

    assert report is not None and "refused" in report.refused["hives"]
    record = service.upkeep.terminal.home.terminals / "dropped-hive-entries.json"
    assert json.loads(record.read_text()) == {}


@pytest.mark.feature("dead-hive-leaves-herdr")
@pytest.mark.parametrize("by_hand", [True, False])
def test_the_command_keeps_whether_an_entry_was_turned_off_by_hand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by_hand: bool
) -> None:
    service, client, store = setup(tmp_path, 0)
    client.reachable = True
    client.ready.add(TARGET)
    passes(service, store, 0, 0)
    client.machines[0]["enabled"] = False
    if not by_hand:
        service.entries.switched = {LABEL}

    assert drop_command(service, client, tmp_path / "home", LABEL, monkeypatch) == 0
    passes(service, store, MINUTE, 6 * MINUTE)

    assert disabled(client) == ([LABEL] if by_hand else [])
    assert labels(client) == ["devbox", LABEL]


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_a_removal_that_ran_though_herdr_gave_no_answer_keeps_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, client, store = setup(tmp_path, 0)
    passes(service, store, 0, 59 * MINUTE)

    def late(command: list[str]) -> subprocess.CompletedProcess[str]:
        client.machines = [entry for entry in client.machines if entry["id"] != command[-1]]
        raise subprocess.TimeoutExpired(command, 30)

    monkeypatch.setattr(client, "_remove", late)
    passes(service, store, HOUR, HOUR)
    client.ready.add(TARGET)
    passes(service, store, 61 * MINUTE, 66 * MINUTE)

    assert labels(client) == ["devbox", LABEL]
