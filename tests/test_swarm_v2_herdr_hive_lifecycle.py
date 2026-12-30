import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import auth, machine, registry, remove
from scripts.swarm.store import RedisStore
from scripts.swarm_v2.herdr import hive_lifecycle, operator_setup
from scripts.swarm_v2.herdr.operator_service import Service
from scripts.swarm_v2.herdr.upkeep import Upkeep
from tests import sv2_hdr03_cases as cases

pytestmark = pytest.mark.unit
NOW = 2_000_000
LIMIT = hive_lifecycle.UNREACHABLE_MS
LABEL = "hive-jr63"
TARGET = "ssh://worker@10.10.30.207:2225"
KEY = "[10.10.30.207]:2225 ssh-ed25519 fixture"


class Client(cases.Herdr):
    reachable: bool = False

    def __init__(self) -> None:
        self.answers: set[str] = set()
        super().__init__(
            [
                {"id": "hive", "label": LABEL, "target": TARGET, "session": "default", "enabled": True},
                {"id": "manual", "label": "devbox", "target": "ssh://user@devbox", "session": "default"},
            ],
            set(),
        )

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        if command[0] == "ssh":
            self.commands.append(list(command))
            answered = command[5] in self.ready
            return subprocess.CompletedProcess(command, 0 if answered else 1, "", "")
        if command[0] == "ssh-keygen":
            self.commands.append(list(command))
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[:2] == ["herdr", "--machine"]:
            self.commands.append(list(command))
            answered = self.reachable or command[2] in self.answers
            return subprocess.CompletedProcess(command, 0 if answered else 1, "", "")
        return super().__call__(command)


def setup(tmp_path: Path, beat: int | None) -> tuple[Service, Client, RedisStore]:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    if beat is not None:
        registry.update(store.redis, "hive-three", [f"name={LABEL}"])
        registry.beat(store.redis, "hive-three", {"heartbeat_at": beat})
    client = Client()
    terminal = cases.client_terminal(tmp_path, client, "test-workers")
    known = tmp_path / ".ssh" / "known_hosts"
    known.parent.mkdir(parents=True)
    known.write_text("[10.10.30.207]:2225 ssh-ed25519 fixture\n")

    def connect() -> RedisStore:
        return store

    def clock() -> float:
        return NOW / 1000

    return Service(Upkeep(terminal), connect, clock), client, store


def advance(service: Service, elapsed_ms: int) -> None:
    def clock() -> float:
        return (NOW + elapsed_ms) / 1000

    service.clock = clock


def disabled(client: Client) -> list[str]:
    return [entry["label"] for entry in client.machines if entry.get("enabled") is False]


def removals(client: Client) -> list[list[str]]:
    removing = ["herdr", "machine", "remove"]
    return [command for command in client.commands if command[0] == "ssh-keygen" or command[:3] == removing]


@pytest.mark.feature("herdr-hive-lifecycle")
@pytest.mark.parametrize("beat", [None, NOW - LIMIT, NOW - LIMIT - 1])
def test_unregistered_and_unplugged_hives_are_disabled_never_removed_and_keep_their_host_key(
    tmp_path: Path, beat: int | None, capsys: pytest.CaptureFixture[str]
) -> None:
    service, client, _ = setup(tmp_path, beat)

    service.run_pass()
    assert disabled(client) == []
    advance(service, LIMIT)
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]
    assert disabled(client) == [LABEL]
    assert ["herdr", "machine", "disable", "hive"] in client.commands
    assert not removals(client)
    assert (tmp_path / ".ssh" / "known_hosts").read_text() == f"{KEY}\n"
    assert f"disabled herdr machine {LABEL}: hive unreachable for 900 seconds" in capsys.readouterr().out


@pytest.mark.feature("herdr-hive-lifecycle")
@pytest.mark.parametrize("age", [0, 30_000, LIMIT - 1])
def test_a_brief_restart_keeps_the_saved_machine_and_host_key(tmp_path: Path, age: int) -> None:
    service, client, _ = setup(tmp_path, NOW - age)

    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]
    assert not client.mutating()
    assert not [command for command in client.commands if command[0] == "ssh-keygen"]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_lifecycle_cleanup_runs_even_when_worker_attempts_do_not_change(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, NOW)
    service.run_pass()

    def clock() -> float:
        return (NOW + LIMIT + 1) / 1000

    service.clock = clock
    service.run_pass()

    assert disabled(client) == [LABEL]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_recovered_hive_keeps_its_machine_past_the_first_outage_deadline(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW - LIMIT + 1)
    service.run_pass()
    registry.beat(store.redis, "hive-three", {"heartbeat_at": NOW + LIMIT})
    client.reachable = True

    def clock() -> float:
        return (NOW + LIMIT + 1) / 1000

    service.clock = clock
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_explicit_removal_reaches_another_client_with_a_custom_hive_name(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    client.machines[0]["label"] = "custom-hive"
    plan = remove.Plan("hive-three", "custom-hive", "")

    remove.unregister(store.redis, plan, tmp_path)
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == ["devbox"]
    assert ["ssh-keygen", "-R", "[10.10.30.207]:2225", "-f", str(tmp_path / ".ssh" / "known_hosts")] in client.commands


@pytest.mark.feature("herdr-hive-lifecycle")
def test_dry_run_removal_does_not_retire_another_clients_machine(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    plan = remove.Plan("hive-three", LABEL, "", dry_run=True)

    remove.unregister(store.redis, plan, tmp_path)
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_readding_a_removed_name_clears_its_removal_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, store = setup(tmp_path, NOW)
    plan = remove.Plan("hive-three", LABEL, "")
    remove.unregister(store.redis, plan, tmp_path)

    def ui(*args: Any) -> None:
        return None

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(machine, "check_ui", ui)
    machine.save(store.redis, "operator", TARGET, LABEL, run)

    assert LABEL not in machine.removed(store.redis)


@pytest.mark.feature("herdr-hive-lifecycle")
@pytest.mark.parametrize("label", ["devbox", "swarm-hive-tools", "my-swarm-hive-003", "hive-tools"])
def test_unrelated_manual_machine_names_are_never_removed(tmp_path: Path, label: str) -> None:
    service, client, _ = setup(tmp_path, None)
    client.machines[0]["label"] = label

    service.run_pass()

    assert len(client.machines) == 2
    assert not client.mutating()


@pytest.mark.feature("herdr-hive-lifecycle")
@pytest.mark.parametrize("elapsed", [LIMIT - 1, LIMIT, LIMIT + 1])
def test_a_hive_that_never_reports_has_a_bounded_startup_grace(tmp_path: Path, elapsed: int) -> None:
    service, client, _ = setup(tmp_path, 0)
    service.run_pass()
    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]

    advance(service, elapsed)
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]
    assert disabled(client) == ([LABEL] if elapsed >= LIMIT else [])


@pytest.mark.feature("herdr-hive-lifecycle")
def test_an_unreadable_catalog_reports_failure_without_removing_machines(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, None)
    client.listing = "unreadable"

    report = service.run_pass()

    assert report is not None
    assert "not JSON" in report.refused["hives"]
    assert len(client.machines) == 2
    assert not client.mutating()


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_reachable_hive_is_kept_even_when_its_heartbeat_daemon_is_stale(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, NOW - LIMIT - 1)
    client.reachable = True

    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]
    assert ["herdr", "--machine", LABEL, "status", "server", "--json"] in client.commands


@pytest.mark.feature("herdr-hive-lifecycle")
def test_an_outage_after_a_stale_heartbeat_still_gets_the_full_restart_grace(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, NOW - LIMIT - 1)
    service.run_pass()
    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]

    advance(service, LIMIT - 1)
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_startup_failure_expires_even_when_the_member_has_no_hive_record(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, None)
    auth.mint(store.redis, LABEL)
    service.run_pass()
    assert disabled(client) == []

    advance(service, LIMIT)
    service.run_pass()

    assert disabled(client) == [LABEL]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_outage_deadlines_survive_scheduled_service_recreation(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, 0)
    service.run_pass()
    placement = operator_setup.Placement(tmp_path / "operator-state")
    placement.state.parent.mkdir(parents=True)
    placement.state.write_text(json.dumps(service.saved()))
    saved = operator_setup._saved(placement)
    assert saved is not None
    replacement = Service(Upkeep(service.upkeep.terminal), service.connect)
    replacement.resume(saved)

    advance(replacement, LIMIT)
    replacement.run_pass()

    assert disabled(client) == [LABEL]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_successful_connection_resets_the_outage_deadline(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, 0)
    service.run_pass()
    advance(service, LIMIT - 1)
    client.reachable = True
    service.run_pass()

    advance(service, LIMIT + 1)
    client.reachable = False
    service.run_pass()

    assert disabled(client) == []
    advance(service, 2 * LIMIT + 1)
    service.run_pass()
    assert disabled(client) == [LABEL]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_replacing_a_saved_target_starts_a_new_outage_grace(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, 0)
    service.run_pass()
    client.machines[0]["target"] = "ssh://worker@10.10.30.207:2226"

    advance(service, LIMIT)
    service.run_pass()

    assert disabled(client) == []
    advance(service, 2 * LIMIT)
    service.run_pass()
    assert disabled(client) == [LABEL]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_manually_forgotten_machine_loses_its_outage_state(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, 0)
    service.run_pass()
    assert LABEL in service.saved()["hive_outages"]
    client.machines.pop(0)

    service.run_pass()

    assert service.saved()["hive_outages"] == {}


@pytest.mark.feature("herdr-hive-lifecycle")
def test_explicit_removal_records_the_hive_removed_reason(tmp_path: Path) -> None:
    _, _, store = setup(tmp_path, NOW)

    remove.unregister(store.redis, remove.Plan("hive-three", LABEL, ""), tmp_path)

    assert machine.removed(store.redis) == {LABEL: "hive removed"}


@pytest.mark.feature("herdr-hive-lifecycle")
def test_the_status_probe_is_bounded_by_the_herdr_timeout() -> None:
    seen: list[Any] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs["timeout"])
        return subprocess.CompletedProcess(command, 0, "", "")

    assert hive_lifecycle.reachable(LABEL, run)
    assert seen == [machine.HERDR_TIMEOUT_S]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_an_unreachable_disable_drops_its_outage_state(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, 0)
    service.run_pass()
    advance(service, LIMIT)

    service.run_pass()

    assert disabled(client) == [LABEL]
    assert service.saved()["hive_outages"] == {}


@pytest.mark.feature("herdr-hive-lifecycle")
def test_an_unregistered_custom_label_drops_its_outage_state(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, 0)
    client.machines[0]["label"] = "custom-hive"
    registry.forget(store.redis, "hive-three")
    registry.register(store.redis, "hive-three", "custom-hive", [])
    service.run_pass()
    assert "custom-hive" in service.saved()["hive_outages"]
    registry.forget(store.redis, "hive-three")

    service.run_pass()

    assert service.saved()["hive_outages"] == {}
    assert [entry["label"] for entry in client.machines] == ["custom-hive", "devbox"]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_adding_a_member_name_again_clears_its_removal_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, store = setup(tmp_path, NOW)
    remove.unregister(store.redis, remove.Plan("hive-three", LABEL, ""), tmp_path)
    auth.mint(store.redis, LABEL)

    def ui(*args: Any) -> None:
        return None

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(machine, "check_ui", ui)
    machine.add(store.redis, "operator", TARGET, LABEL, machine.Delivery("https://ledger", "redis://localhost"), run)

    assert LABEL not in machine.removed(store.redis)


def alive(store: RedisStore, service: Service, elapsed_ms: int) -> None:
    advance(service, elapsed_ms)
    registry.beat(store.redis, "hive-three", {"heartbeat_at": NOW + elapsed_ms})


def recreated(service: Service, saved: dict[str, Any]) -> Service:
    replacement = Service(Upkeep(service.upkeep.terminal), service.connect, service.clock)
    replacement.resume(saved)
    return replacement


def drained(store: RedisStore, client: Client) -> None:
    registry.update(store.redis, "hive-three", ["draining=yes"])
    client.machines.pop(0)


def relabeled(store: RedisStore, client: Client) -> None:
    client.machines[0]["label"] = "spare"


def moved(store: RedisStore, client: Client) -> None:
    client.machines[0].update(label="spare", target="spare@10.10.30.207:2225")


def retired(store: RedisStore, client: Client) -> None:
    machine.removal(store.redis, LABEL, "hive removed")


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_live_hive_keeps_its_machine_through_a_long_outage(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    service.run_pass()
    alive(store, service, LIMIT + 1)

    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]
    assert not client.mutating()
    assert not [command for command in client.commands if command[0] == "ssh-keygen"]
    advance(service, 2 * LIMIT + 1)
    service.run_pass()
    assert disabled(client) == [LABEL]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_hive_known_by_its_member_name_keeps_and_regains_its_machine(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, None)
    member = auth.mint(store.redis, LABEL)["id"]
    registry.update(store.redis, member, ["max-agents=2"])
    registry.beat(store.redis, member, {"heartbeat_at": NOW})
    service.run_pass()
    advance(service, LIMIT + 1)
    registry.beat(store.redis, member, {"heartbeat_at": NOW + LIMIT + 1})
    service.run_pass()
    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]
    client.machines.pop(0)
    client.ready.add(TARGET)

    service.run_pass()

    assert [entry["label"] for entry in client.machines] == ["devbox", LABEL]
    assert client.adds(LABEL) == 1


@pytest.mark.feature("herdr-hive-lifecycle")
@pytest.mark.parametrize("cleared", [True, False])
def test_a_forgotten_hive_is_restored_once_live_with_its_saved_host_key(
    tmp_path: Path, cleared: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    service, client, store = setup(tmp_path, NOW)
    known = tmp_path / ".ssh" / "known_hosts"
    service.run_pass()
    client.machines.pop(0)
    if cleared:
        known.write_text("")
    client.ready.add(TARGET)
    advance(service, LIMIT + 1)
    service.run_pass()
    assert client.adds(LABEL) == 0

    alive(store, service, LIMIT + 2)
    service.run_pass()
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == ["devbox", LABEL]
    assert client.adds(LABEL) == 1
    assert ["herdr", "machine", "add", "--label", LABEL, "--remote-session", "default", TARGET] in client.commands
    assert known.read_text() == f"{KEY}\n"
    assert f"restored herdr machine {LABEL}" in capsys.readouterr().out


@pytest.mark.feature("herdr-hive-lifecycle")
def test_saved_machines_hold_their_own_host_keys_and_survive_service_recreation(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, NOW)
    known = tmp_path / ".ssh" / "known_hosts"
    alias = "alias,[10.10.30.207]:2225\tssh-ed25519 alias"
    known.write_text(f"devbox ssh-ed25519 other\n\n[10.10.30.207]:2226 ssh-ed25519 other\n{alias}\n{KEY}\n")
    service.run_pass()
    placement = operator_setup.Placement(tmp_path / "operator-state")
    placement.state.parent.mkdir(parents=True)
    placement.state.write_text(json.dumps(service.saved()))
    saved = operator_setup._saved(placement)
    assert saved is not None
    replacement = recreated(service, saved)
    resumed = json.loads(json.dumps(replacement.saved()))["hive_machines"]
    client.machines.pop(0)
    client.ready.add(TARGET)

    replacement.run_pass()

    assert saved["hive_machines"] == {LABEL: {"target": TARGET, "host_keys": [alias, KEY], "failed_at": None}}
    assert resumed == saved["hive_machines"]
    assert client.adds(LABEL) == 1


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_state_file_from_before_saved_machines_resumes_with_none_saved(tmp_path: Path) -> None:
    service, _, _ = setup(tmp_path, NOW)
    service.run_pass()
    older = {key: value for key, value in service.saved().items() if key != "hive_machines"}

    replacement = recreated(service, older)

    assert replacement.saved()["hive_machines"] == {}


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_failed_restore_is_reported_and_retried_without_refusing_the_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    service, client, store = setup(tmp_path, NOW)
    service.run_pass()
    client.machines.pop(0)

    report = service.run_pass()
    failed = capsys.readouterr().out
    client.ready.add(TARGET)
    service = recreated(service, json.loads(json.dumps(service.saved())))
    alive(store, service, hive_lifecycle.RESTORE_RETRY_MS - 1)
    service.run_pass()
    assert client.adds(LABEL) == 1
    alive(store, service, hive_lifecycle.RESTORE_RETRY_MS)
    service.run_pass()

    assert report is None or "hives" not in report.refused
    assert f"could not restore herdr machine {LABEL}" in failed
    assert client.adds(LABEL) == 2
    assert [entry["label"] for entry in client.machines] == ["devbox", LABEL]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_hive_missing_from_a_registry_read_keeps_its_machine_host_key_and_saved_entry(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    service.run_pass()
    kept = service.saved()["hive_machines"]
    registry.forget(store.redis, "hive-three")

    service.run_pass()
    registry.update(store.redis, "hive-three", [f"name={LABEL}"])
    alive(store, service, 30_000)
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]
    assert disabled(client) == []
    assert not client.mutating()
    assert not removals(client)
    assert (tmp_path / ".ssh" / "known_hosts").read_text() == f"{KEY}\n"
    assert service.saved()["hive_machines"] == kept


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_disabled_machine_is_enabled_again_once_its_hive_is_live(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    service, client, store = setup(tmp_path, 0)
    service.run_pass()
    advance(service, LIMIT)
    service.run_pass()
    advance(service, 2 * LIMIT)
    service.run_pass()
    assert disabled(client) == [LABEL]

    alive(store, service, 2 * LIMIT + 1)
    client.reachable = True
    service.run_pass()
    service.run_pass()

    assert [entry["label"] for entry in client.machines] == [LABEL, "devbox"]
    assert disabled(client) == []
    assert [command for command in client.commands if command[:3] == ["herdr", "machine", "enable"]] == [
        ["herdr", "machine", "enable", "hive"]
    ]
    assert client.adds(LABEL) == 0
    assert not removals(client)
    assert f"enabled herdr machine {LABEL}: hive live again" in capsys.readouterr().out


@pytest.mark.feature("herdr-hive-lifecycle")
def test_the_setup_refresh_keeps_the_saved_machines_a_restore_needs(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    known = tmp_path / ".ssh" / "known_hosts"
    service.run_pass()
    placement = operator_setup.Placement(tmp_path / "operator-state")
    placement.state.parent.mkdir(parents=True)
    placement.state.write_text(json.dumps(service.saved()))

    operator_setup.reset_sync(placement)
    saved = operator_setup._saved(placement)
    assert saved is not None
    replacement = recreated(service, saved)
    client.machines.pop(0)
    known.write_text("")
    client.ready.add(TARGET)
    alive(store, replacement, 15_000)
    replacement.run_pass()

    assert (saved["due"], saved["seen"], saved["synced"]) == (True, {}, None)
    assert saved["hive_machines"] == {LABEL: {"target": TARGET, "host_keys": [KEY], "failed_at": None}}
    assert client.adds(LABEL) == 1
    assert known.read_text() == f"{KEY}\n"


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_live_hive_that_herdr_never_held_gets_no_guessed_machine(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, NOW)
    client.machines.pop(0)
    client.ready.add(TARGET)

    service.run_pass()

    assert client.adds(LABEL) == 0
    assert [entry["label"] for entry in client.machines] == ["devbox"]


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_restore_without_a_saved_host_key_leaves_known_hosts_absent(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, NOW)
    known = tmp_path / ".ssh" / "known_hosts"
    known.unlink()
    service.run_pass()
    client.machines.pop(0)
    client.ready.add(TARGET)

    service.run_pass()

    assert client.adds(LABEL) == 1
    assert not known.exists()


@pytest.mark.feature("herdr-hive-lifecycle")
def test_restore_moves_past_skipped_and_failed_hives_within_the_herdr_timeout(tmp_path: Path) -> None:
    timeouts: list[int] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 1 if argv[-1] == "ssh://worker@failing" else 0, "", "refused")

    live: dict[str, dict[str, Any]] = {"hive-a": {"draining": "yes"}, "hive-b": {}, "hive-c": {}}
    saved = {
        "hive-a": hive_lifecycle.SavedMachine("ssh://worker@hive-a", (), None),
        "hive-b": hive_lifecycle.SavedMachine("ssh://worker@failing", (), None),
        "hive-c": hive_lifecycle.SavedMachine("ssh://worker@hive-c", (), None),
    }

    lines = hive_lifecycle.restore(live, {}, {}, saved, tmp_path / "known_hosts", run, NOW)

    assert lines == [
        "could not restore herdr machine hive-b: herdr exited 1: refused",
        "restored herdr machine hive-c from ssh://worker@hive-c",
    ]
    assert timeouts == [machine.HERDR_TIMEOUT_S, machine.HERDR_TIMEOUT_S]


@pytest.mark.feature("hive-code-names")
def test_a_renamed_hive_whose_machine_is_gone_is_restored_once_under_its_code(tmp_path: Path) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "", "")

    live: dict[str, dict[str, Any]] = {"swarm-hive-003": {}, LABEL: {}}
    saved = {label: hive_lifecycle.SavedMachine(TARGET, (), None) for label in live}

    lines = hive_lifecycle.restore(live, {}, {}, saved, tmp_path / "known_hosts", run, NOW)

    assert lines == [f"restored herdr machine {LABEL} from {TARGET}"]


@pytest.mark.feature("herdr-hive-lifecycle")
@pytest.mark.parametrize("change", [drained, relabeled, moved, retired])
def test_a_live_hive_is_restored_only_from_its_own_unclaimed_saved_machine(
    tmp_path: Path, change: Callable[[RedisStore, Client], None]
) -> None:
    service, client, store = setup(tmp_path, NOW)
    client.ready.add(TARGET)
    service.run_pass()
    change(store, client)

    service.run_pass()
    service.run_pass()

    assert LABEL not in [entry["label"] for entry in client.machines]
    assert client.adds(LABEL) == 0


PODS = {f"{LABEL}-0": "ssh://worker@10.10.30.207:2230", f"{LABEL}-1": "ssh://worker@10.10.30.207:2231"}


def two_pods(tmp_path: Path, beat: int) -> tuple[Service, Client, RedisStore]:
    service, client, store = setup(tmp_path, beat)
    client.machines[:1] = [
        {"id": label, "label": label, "target": target, "session": "default", "enabled": True}
        for label, target in PODS.items()
    ]
    client.ready.update(PODS.values())
    return service, client, store


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_renamed_hives_old_label_stays_unrestored_once_its_code_name_has_pods(tmp_path: Path) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1 if argv[-1] == TARGET else 0, "", "refused")

    record = {"id": "hive-three", "name": LABEL, "made_as": "swarm-hive-003"}
    hives = {"swarm-hive-003": record, **{label: record for label in PODS}}
    saved = {"swarm-hive-003": hive_lifecycle.SavedMachine(TARGET, (), None)}

    lines = hive_lifecycle.restore(hives, PODS, {}, saved, tmp_path / "known_hosts", run, NOW)

    assert lines == []


@pytest.mark.feature("herdr-hive-lifecycle")
@pytest.mark.parametrize(
    ("old", "current", "port"),
    [("swarm-hive-003", "hive-z54s", 2230), ("swarm-hive-005", "hive-8k2g", 2250)],
)
def test_a_saved_alias_is_replaced_by_pods_with_the_same_identity_after_both_names_change(
    tmp_path: Path, old: str, current: str, port: int
) -> None:
    record = {"id": "stable-hive", "name": current, "made_as": current}
    pods = {f"{current}-{index}": f"ssh://worker@10.10.30.207:{port + index}" for index in range(2)}
    live = {old: record, **{label: record for label in pods}}
    saved = {old: hive_lifecycle.SavedMachine(TARGET, (), None)}
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "refused")

    assert hive_lifecycle.restore(live, pods, {}, saved, tmp_path / "known_hosts", run, NOW) == []
    assert calls == []
    assert old in saved


@pytest.mark.feature("herdr-hive-lifecycle")
def test_a_renamed_hive_without_pods_is_still_restored_under_its_code_name(tmp_path: Path) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "", "")

    record = {"id": "hive-three", "name": LABEL, "made_as": "swarm-hive-003"}
    hives = {"swarm-hive-003": record, LABEL: record}
    moved_to = "ssh://worker@10.10.30.207:2230"
    saved = {LABEL: hive_lifecycle.SavedMachine(moved_to, (), None)}

    lines = hive_lifecycle.restore(hives, {"swarm-hive-003": TARGET}, {}, saved, tmp_path / "known_hosts", run, NOW)

    assert lines == [f"restored herdr machine {LABEL} from {moved_to}"]


def labels(client: Client) -> list[str]:
    return sorted(entry["label"] for entry in client.machines)


@pytest.mark.feature("herdr-hive-pod-terminals")
def test_neither_pod_terminal_of_a_live_hive_is_disabled(tmp_path: Path) -> None:
    service, client, store = two_pods(tmp_path, NOW)
    service.run_pass()
    alive(store, service, LIMIT + 1)

    service.run_pass()

    assert disabled(client) == []


@pytest.mark.feature("herdr-hive-pod-terminals")
def test_both_pod_terminals_of_a_live_hive_are_restored_on_their_shared_address(tmp_path: Path) -> None:
    service, client, _ = two_pods(tmp_path, NOW)
    service.run_pass()
    del client.machines[:2]

    service.run_pass()
    service.run_pass()

    assert labels(client) == ["devbox", *PODS]
    assert {entry["label"]: entry["target"] for entry in client.machines if entry["label"] in PODS} == PODS
    assert [client.adds(label) for label in PODS] == [1, 1]


@pytest.mark.feature("herdr-hive-pod-terminals")
def test_both_pod_terminals_are_disabled_with_their_dead_hive_and_enabled_once_it_lives(tmp_path: Path) -> None:
    service, client, store = two_pods(tmp_path, 0)
    service.run_pass()
    advance(service, LIMIT)
    service.run_pass()
    assert disabled(client) == list(PODS)

    alive(store, service, LIMIT + 1)
    client.reachable = True
    service.run_pass()

    assert disabled(client) == []


@pytest.mark.feature("herdr-hive-pod-terminals")
def test_a_pod_terminal_whose_hive_no_store_knows_is_disabled(tmp_path: Path) -> None:
    service, client, _ = two_pods(tmp_path, NOW)
    client.machines[0].update(label="hive-zz99-0")
    service.run_pass()
    advance(service, LIMIT)

    service.run_pass()

    assert "hive-zz99-0" in disabled(client)


@pytest.mark.feature("herdr-hive-pod-terminals")
def test_removing_a_hive_removes_both_pod_terminals_and_restores_neither(tmp_path: Path) -> None:
    service, client, store = two_pods(tmp_path, NOW)
    service.run_pass()
    machine.removal(store.redis, LABEL, "hive removed")

    service.run_pass()
    service.run_pass()

    assert labels(client) == ["devbox"]
    assert [client.adds(label) for label in PODS] == [0, 0]


@pytest.mark.feature("herdr-hive-pod-terminals")
def test_a_hive_named_like_a_pod_outlives_the_removal_of_the_hive_it_resembles(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, None)
    auth.mint(store.redis, "swarm-hive-003-1")
    client.machines[0]["label"] = "swarm-hive-003-1"
    machine.removal(store.redis, "swarm-hive-003", "hive removed")

    service.run_pass()

    assert labels(client) == ["devbox", "swarm-hive-003-1"]


@pytest.mark.feature("hive-two-pods-remove-and-rename")
def test_a_sync_whose_machines_all_carry_a_hive_name_reads_no_member_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, client, _ = setup(tmp_path, NOW)
    del client.machines[1]
    monkeypatch.setattr(auth, "members", lambda redis: pytest.fail("a joined host may not read member records"))

    service.run_pass()

    assert labels(client) == [LABEL]


@pytest.mark.feature("herdr-hive-pod-terminals")
def test_the_single_terminal_a_hive_had_does_not_come_back_beside_its_pod_terminals(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, NOW)
    client.ready.add(TARGET)
    service.run_pass()
    client.machines[0].update(label=f"{LABEL}-0", target=PODS[f"{LABEL}-0"])

    service.run_pass()
    service.run_pass()

    assert labels(client) == ["devbox", f"{LABEL}-0"]


def reported_pods(store: RedisStore) -> None:
    registry.beat(
        store.redis,
        "hive-three",
        {
            "members": {
                f"worker-{index}": {"heartbeat_at": NOW, "draining": "no", "terminal_target": target}
                for index, target in enumerate(PODS.values())
            }
        },
    )


@pytest.mark.feature("herdr-follows-hive-pods")
def test_a_live_heartbeat_does_not_enable_a_disabled_unreachable_address(tmp_path: Path) -> None:
    service, client, _ = setup(tmp_path, NOW)
    client.machines[0]["enabled"] = False

    service.run_pass()

    assert disabled(client) == [LABEL]
    assert not client.mutating()


@pytest.mark.feature("herdr-follows-hive-pods")
def test_only_the_disabled_pod_whose_own_address_answers_is_enabled(tmp_path: Path) -> None:
    service, client, _ = two_pods(tmp_path, NOW)
    for entry in client.machines[:2]:
        entry["enabled"] = False
    client.answers.add(f"{LABEL}-1")

    service.run_pass()

    assert disabled(client) == [f"{LABEL}-0"]
    assert ["herdr", "machine", "enable", f"{LABEL}-1"] in client.commands


@pytest.mark.feature("herdr-follows-hive-pods")
def test_live_pod_addresses_are_discovered_once_with_the_same_hives_trusted_key(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    reported_pods(store)
    client.ready.update(PODS.values())

    service.run_pass()
    service.run_pass()

    assert {entry["label"]: entry["target"] for entry in client.machines if entry["label"] in PODS} == PODS
    assert [client.adds(label) for label in PODS] == [1, 1]
    known = (tmp_path / ".ssh" / "known_hosts").read_text()
    assert "[10.10.30.207]:2230 ssh-ed25519 fixture\n" in known
    assert "[10.10.30.207]:2231 ssh-ed25519 fixture\n" in known
    assert LABEL in labels(client)
    assert not any("restart" in command or "kill" in command for command in client.commands)


@pytest.mark.feature("herdr-follows-hive-pods")
def test_a_live_pod_is_discovered_from_its_siblings_trusted_entry(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    reported_pods(store)
    client.machines[0].update(label=f"{LABEL}-1", target=PODS[f"{LABEL}-1"])
    known = tmp_path / ".ssh" / "known_hosts"
    known.write_text("[10.10.30.207]:2231 ssh-ed25519 fixture\n")
    client.ready.update(PODS.values())

    service.run_pass()
    service.run_pass()

    assert labels(client) == ["devbox", *PODS]
    assert [client.adds(label) for label in PODS] == [1, 0]
    assert "[10.10.30.207]:2230 ssh-ed25519 fixture\n" in known.read_text()


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize("answers", [False, True])
def test_an_existing_pod_follows_its_changed_address_only_after_the_new_address_answers(
    tmp_path: Path, answers: bool
) -> None:
    service, client, store = two_pods(tmp_path, NOW)
    known = tmp_path / ".ssh" / "known_hosts"
    known.write_text("[10.10.30.207]:2230 ssh-ed25519 fixture\n")
    registry.beat(
        store.redis,
        "hive-three",
        {
            "members": {
                "worker-0": {"heartbeat_at": NOW, "draining": "no", "terminal_target": "ssh://worker@192.0.2.10:2250"}
            }
        },
    )
    if answers:
        client.ready.add("ssh://worker@192.0.2.10:2250")

    service.run_pass()
    service.run_pass()

    target = next(entry["target"] for entry in client.machines if entry["label"] == f"{LABEL}-0")
    assert target == ("ssh://worker@192.0.2.10:2250" if answers else PODS[f"{LABEL}-0"])
    assert client.adds(f"{LABEL}-0") == (1 if answers else 0)
    assert not any("restart" in command or "kill" in command for command in client.commands)
    if answers:
        probe = next(command for command in client.commands if command[0] == "ssh")
        assert probe[1:5] == ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]


@pytest.mark.feature("herdr-follows-hive-pods")
def test_a_reachable_entry_of_another_hive_never_retires_the_legacy_entry(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    reported_pods(store)
    other = f"{LABEL}-0"
    registry.register(store.redis, "other-hive", other, [])
    registry.beat(store.redis, "other-hive", {"heartbeat_at": NOW})
    client.machines.append({"id": "other", "label": other, "target": PODS[other], "enabled": True})
    client.answers.add(other)

    service.run_pass()

    assert LABEL in labels(client)
    assert other in labels(client)
    assert ["herdr", "machine", "remove", "hive"] not in client.commands


@pytest.mark.feature("herdr-follows-hive-pods")
def test_discovery_never_uses_another_machines_host_key(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    reported_pods(store)
    known = tmp_path / ".ssh" / "known_hosts"
    known.write_text("devbox ssh-ed25519 other\n")
    client.ready.update(PODS.values())

    service.run_pass()

    assert [client.adds(label) for label in PODS] == [0, 0]
    assert known.read_text() == "devbox ssh-ed25519 other\n"


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize("answers", [False, True])
def test_the_old_terminal_is_retired_only_after_a_live_pod_address_answers(tmp_path: Path, answers: bool) -> None:
    service, client, store = setup(tmp_path, NOW)
    reported_pods(store)
    client.machines.append({"id": "pod-zero", "label": f"{LABEL}-0", "target": PODS[f"{LABEL}-0"], "enabled": True})
    if answers:
        client.answers.add(f"{LABEL}-0")

    service.run_pass()
    service.run_pass()

    assert (LABEL in labels(client)) is not answers
    assert "devbox" in labels(client)
    assert not any("restart" in command or "kill" in command for command in client.commands)


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize("has_live_hive", [False, True])
@pytest.mark.parametrize("target", [None, "", "invalid"])
def test_legacy_retirement_without_live_pod_targets_runs_no_herdr_command(
    tmp_path: Path, has_live_hive: bool, target: str | None
) -> None:
    from subprocess import CompletedProcess
    from unittest.mock import Mock

    from scripts.swarm_v2.herdr import hive_lifecycle

    _, _, store = setup(tmp_path, NOW)
    hive = registry.hives(store.redis)[0]
    hive["members"] = {"worker-0": {"heartbeat_at": NOW, "terminal_target": target}}
    run = Mock(return_value=CompletedProcess([], 0, "[]", ""))

    assert hive_lifecycle.retire_legacy({LABEL: hive} if has_live_hive else {}, {}, {}, {}, run, NOW) == []
    run.assert_not_called()


@pytest.mark.feature("herdr-follows-hive-pods")
def test_a_removed_hive_is_not_discovered_again_from_live_pod_reports(tmp_path: Path) -> None:
    service, client, store = setup(tmp_path, NOW)
    reported_pods(store)
    client.ready.update(PODS.values())
    machine.removal(store.redis, LABEL, "hive removed")

    service.run_pass()
    service.run_pass()

    assert labels(client) == ["devbox"]
    assert [client.adds(label) for label in PODS] == [0, 0]


@pytest.mark.feature("herdr-follows-hive-pods")
def test_a_pod_heartbeat_carries_its_explicit_terminal_target(tmp_path: Path) -> None:
    _, _, store = setup(tmp_path, NOW)

    registry.join(store.redis, "hive-three", "worker-0", NOW, target=PODS[f"{LABEL}-0"])

    record = registry.show(store.redis, "hive-three")
    assert record is not None
    assert record["members"]["worker-0"]["terminal_target"] == PODS[f"{LABEL}-0"]


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize(
    "member, expected", [("worker-0", "ssh://worker@10.10.30.207:2230"), ("worker-1", ""), ("local", "")]
)
def test_only_an_explicit_chart_target_is_advertised(
    monkeypatch: pytest.MonkeyPatch, member: str, expected: str
) -> None:
    monkeypatch.setenv("HIVE_TERMINAL_TARGETS", '{"0": "ssh://worker@10.10.30.207:2230"}')

    assert machine.pod_target(member) == expected
