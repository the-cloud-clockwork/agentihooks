import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from scripts.hive import auth, cli, machine, registry, remove

if TYPE_CHECKING:
    from tests.store_double import StoreDouble

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("codes_in_order")]

URL = "https://hive.example:8770"
PUBLIC = "redis://hive.example:6380/2"
CLOUD = "ssh://worker@203.0.113.9:22"


@pytest.fixture
def admin():
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    registry.update(redis, "root", ["ui=yes", "name=hive-rt55"])
    registry.beat(redis, "root", {"heartbeat_at": registry.wall_ms()})
    return redis


class Run:
    def __init__(self, saved=()):
        self.saved = list(saved)
        self.calls = []

    def __call__(self, argv, **kwargs):
        if argv == list(machine.LIST):
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.saved), "")
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")


def _members(redis):
    return [f"{auth.PREFIX}:member:{member}" for member in sorted(auth.members(redis))]


def _add(redis, run, target=CLOUD, label="hive-ab23"):
    return machine.add(redis, "root", target, label, machine.Delivery(URL, PUBLIC), run)


@pytest.mark.feature("hive-code-names")
def test_each_machine_keeps_the_code_it_was_given(admin: "StoreDouble") -> None:
    assert machine.name(admin, "worker-001", Run()) == "hive-ab23"
    assert machine.name(admin, "worker-002", Run()) == "hive-cd45"
    assert machine.name(admin, "worker-001", Run()) == "hive-ab23"

    assert admin.hgetall(machine.MACHINES) == {"worker-001": "hive-ab23", "worker-002": "hive-cd45"}


@pytest.mark.feature("hive-code-names")
def test_a_new_machine_never_takes_a_code_a_hive_a_member_or_herdr_holds(admin: "StoreDouble") -> None:
    registry.update(admin, "pod", ["name=hive-ab23"])
    auth.mint(admin, "hive-cd45", PUBLIC)
    run = Run([{"id": "a1", "label": "hive-ef67", "target": CLOUD}])

    assert machine.name(admin, "worker-009", run) == "hive-gh78"


def test_a_name_taken_while_it_was_chosen_is_chosen_again(admin, monkeypatch):
    real = admin.pipeline

    def racing(*args, **kwargs):
        pipe = real(*args, **kwargs)
        execute = pipe.execute

        def raced(*inner, **options):
            if not admin.hexists(machine.MACHINES, "worker-009"):
                admin.hset(machine.MACHINES, "worker-009", "hive-ab23")
            return execute(*inner, **options)

        pipe.execute = raced
        return pipe

    monkeypatch.setattr(admin, "pipeline", racing)

    assert machine.name(admin, "worker-001", Run()) == "hive-cd45"
    assert admin.hgetall(machine.MACHINES) == {"worker-009": "hive-ab23", "worker-001": "hive-cd45"}


def test_a_target_saved_under_another_label_is_not_added_to_herdr_again(admin):
    run = Run([{"id": "a1", "label": "anton-2", "target": CLOUD}])

    machine.save(admin, "root", CLOUD, "hive-ab23", run)

    assert run.calls == []


@pytest.mark.parametrize(
    ("target", "host"),
    [
        ("ssh://worker@10.10.30.207:2225", "10.10.30.207:2225"),
        ("worker@10.10.30.207:2225", "10.10.30.207:2225"),
        ("ssh://worker@cloud.example:22", "cloud.example"),
        ("worker@cloud.example", "cloud.example"),
        ("cloud.example", "cloud.example"),
        ("ssh://worker@[2001:db8::1]:2225", "[2001:db8::1]:2225"),
        ("ssh://worker@[2001:db8::1]", "2001:db8::1"),
    ],
)
@pytest.mark.feature("hive-one-per-machine-by-port")
def test_the_machine_of_an_ssh_target_is_its_host(target: str, host: str) -> None:
    assert machine.host(target) == host


@pytest.mark.parametrize(
    "target", ["ssh://worker@cloud.example:abc", "ssh://worker@cloud.example:99999", "ssh://worker@[2001:db8::1"]
)
@pytest.mark.feature("hive-one-per-machine-by-port")
def test_a_target_with_an_invalid_port_or_address_is_refused(target: str) -> None:
    with pytest.raises(auth.HiveError) as refused:
        machine.host(target)

    assert str(refused.value) == f"the SSH target {target!r} names no host"


@pytest.mark.feature("hive-one-per-machine-by-port")
def test_a_saved_machine_with_an_invalid_port_does_not_stop_the_add(admin: "StoreDouble") -> None:
    run = Run([{"id": "a1", "label": "broken", "target": "ssh://worker@203.0.113.9:abc"}])

    grant = _add(admin, run)

    assert [argv[0] for argv in run.calls] == ["herdr", "ssh"]
    assert _members(admin) == [f"{auth.PREFIX}:member:{grant['id']}"]


def test_add_for_a_machine_that_has_its_hive_keeps_the_member_and_herdr_entry(admin):
    first = _add(admin, Run())
    run = Run([{"id": "a1", "label": "hive-ab23", "target": CLOUD}])

    again = _add(admin, run)

    assert again == {"id": first["id"], "name": "hive-ab23"}
    assert run.calls == []
    assert _members(admin) == [f"{auth.PREFIX}:member:{first['id']}"]


def test_a_saved_label_without_a_member_is_not_added_to_herdr_again(admin):
    run = Run([{"id": "a1", "label": "hive-ab23", "target": "ssh://worker@203.0.113.9:2200"}])

    grant = _add(admin, run)

    assert [argv[0] for argv in run.calls] == ["ssh"]
    assert _members(admin) == [f"{auth.PREFIX}:member:{grant['id']}"]


def test_a_hive_whose_herdr_entry_is_gone_is_saved_again_with_its_member(admin):
    first = _add(admin, Run())
    run = Run()

    again = _add(admin, run)

    assert again == {"id": first["id"], "name": "hive-ab23"}
    assert run.calls == [["herdr", "machine", "add", "--label", "hive-ab23", "--remote-session", "default", CLOUD]]
    assert _members(admin) == [f"{auth.PREFIX}:member:{first['id']}"]


def test_a_saved_machine_without_a_host_does_not_stop_the_add(admin):
    run = Run([{"id": "a1", "label": "broken", "target": "ssh://"}, {"id": "a2", "label": "bare"}])

    grant = _add(admin, run)

    assert [argv[0] for argv in run.calls] == ["herdr", "ssh"]
    assert _members(admin) == [f"{auth.PREFIX}:member:{grant['id']}"]


def test_a_target_without_a_host_is_refused():
    with pytest.raises(auth.HiveError) as refused:
        machine.host("ssh://")

    assert str(refused.value) == "the SSH target 'ssh://' names no host"


def test_a_saved_machine_without_a_target_is_not_taken_for_the_added_host(admin):
    run = Run([{"id": "a1", "label": "bare"}])

    grant = _add(admin, run, target="ssh://worker@xxxx:22")

    assert grant["name"] == "hive-ab23"
    assert [argv[0] for argv in run.calls] == ["herdr", "ssh"]


@pytest.mark.feature("hive-one-per-machine-by-port")
def test_a_second_hive_on_a_machine_that_has_one_is_refused(admin: "StoreDouble") -> None:
    run = Run([{"id": "a1", "label": "swarm-hive-1792604647", "target": "ssh://worker@203.0.113.9:22"}])

    with pytest.raises(auth.HiveError) as refused:
        _add(admin, run)

    assert str(refused.value) == (
        "203.0.113.9 already runs hive swarm-hive-1792604647; one machine runs one hive, "
        "so grow it with more max agents"
    )
    assert run.calls == []
    assert _members(admin) == []


@pytest.mark.feature("hive-one-per-machine-by-port")
def test_a_second_hive_on_the_default_port_of_the_same_host_is_refused(admin: "StoreDouble") -> None:
    run = Run([{"id": "a1", "label": "swarm-hive-1792604647", "target": "ssh://worker@203.0.113.9"}])

    with pytest.raises(auth.HiveError) as refused:
        _add(admin, run)

    assert str(refused.value) == (
        "203.0.113.9 already runs hive swarm-hive-1792604647; one machine runs one hive, "
        "so grow it with more max agents"
    )
    assert run.calls == []
    assert _members(admin) == []


@pytest.mark.feature("hive-one-per-machine-by-port")
def test_a_second_hive_on_the_same_port_of_a_host_is_refused(admin: "StoreDouble") -> None:
    run = Run([{"id": "a1", "label": "hive-ef67", "target": "ssh://worker@10.10.30.207:2225"}])

    with pytest.raises(auth.HiveError) as refused:
        _add(admin, run, target="ssh://worker@10.10.30.207:2225", label="hive-ab23")

    assert str(refused.value) == (
        "10.10.30.207:2225 already runs hive hive-ef67; one machine runs one hive, so grow it with more max agents"
    )
    assert run.calls == []
    assert _members(admin) == []


@pytest.mark.feature("hive-one-per-machine-by-port")
def test_a_second_hive_on_another_port_of_the_same_host_is_not_refused(admin: "StoreDouble") -> None:
    run = Run([{"id": "a1", "label": "hive-ef67", "target": "ssh://worker@10.10.30.207:2225"}])

    grant = _add(admin, run, target="ssh://worker@10.10.30.207:2227", label="hive-ab23")

    assert grant["name"] == "hive-ab23"
    assert [argv[0] for argv in run.calls] == ["herdr", "ssh"]
    assert _members(admin) == [f"{auth.PREFIX}:member:{grant['id']}"]


def test_cli_add_names_the_hive_after_its_machine_on_every_run(
    admin: "StoreDouble", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = []
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(machine, "add", lambda *args, **kwargs: calls.append(args[3]) or {"id": "ab12"})
    monkeypatch.setattr(machine.subprocess, "run", Run())
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "root")
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)

    assert cli.main(["add", CLOUD, "--url", URL]) == 0
    assert cli.main(["add", "ssh://worker@198.51.100.4:22", "--url", URL]) == 0
    assert cli.main(["add", CLOUD, "--url", URL]) == 0
    assert cli.main(["add", "ssh://worker@10.10.30.207:2225", "--url", URL]) == 0

    assert calls == ["hive-ab23", "hive-cd45", "hive-ab23", "hive-ef67"]
    assert admin.hgetall(machine.MACHINES) == {
        "203.0.113.9": "hive-ab23",
        "198.51.100.4": "hive-cd45",
        "10.10.30.207:2225": "hive-ef67",
    }
    assert capsys.readouterr().out.splitlines()[0] == f"added {CLOUD} to herdr as hive-ab23; its hive member is ab12"


def test_remove_deletes_the_files_of_a_hive_that_hive_create_named() -> None:
    owned = [
        "k8s/argocd/apps/swarm-hive-1792865339.yaml",
        "k8s/manifests/swarm-hive-1792865339/hive.yaml",
        "k8s/values-overlays/swarm-hive-1792865339/values.yaml",
    ]
    tree = "".join(f"{path}\n" for path in [*owned, "k8s/manifests/hive-ab23/hive.yaml"])
    template = "".join(f"#@ file: {path.replace('swarm-hive-1792865339', '${name}')}\nx: 1\n" for path in owned)

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(argv, 0, template if "-H" in argv else tree, "")

    plan = remove.Plan("m1", "swarm-hive-1792865339", "k8s/x", dry_run=True)

    assert remove.unmanifest(plan, run) == [
        f"would open a pull request into the-cloud-clockwork/antoncore dev deleting {', '.join(owned)} "
        "and merge it once its checks pass"
    ]


@pytest.mark.feature("hive-code-names")
def test_a_machine_whose_counted_name_no_hive_holds_gets_a_code(admin: "StoreDouble") -> None:
    admin.hset(machine.MACHINES, "worker-001", "swarm-hive-002")

    assert machine.name(admin, "worker-001", Run()) == "hive-ab23"
    assert admin.hgetall(machine.MACHINES) == {"worker-001": "hive-ab23"}


@pytest.mark.feature("hive-code-names")
def test_a_known_machine_answers_the_name_of_its_hive_and_writes_nothing(admin: "StoreDouble") -> None:
    auth.mint(admin, "swarm-hive-005", PUBLIC)
    admin.hset(machine.MACHINES, "worker-002", "swarm-hive-005")

    assert machine.name(admin, "worker-002", Run()) == "swarm-hive-005"
    assert admin.hgetall(machine.MACHINES) == {"worker-002": "swarm-hive-005"}


@pytest.mark.feature("hive-label-reserves-identifier")
def test_an_interface_hive_reserves_its_name_and_identifier(admin: "StoreDouble") -> None:
    registry.update(admin, "old-id", ["ui=yes", "name=hive-ab23"])

    assert {"hive-ab23", "old-id"} <= machine.held_names(admin, Run())
