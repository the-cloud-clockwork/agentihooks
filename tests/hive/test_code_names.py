"""agentihooks hive code-names gives every existing hive its code once, in place."""

import json
import subprocess
from typing import Any

import pytest

from scripts.hive import auth, cli, code_names, invite, machine, names, nats_grant, registry, remove, rollout_halts
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit

PUBLIC = "redis://hive.example:6380/2"
SLUG = "demo"


class Herdr:
    def __init__(self, *labels: str) -> None:
        self.saved = [{"id": f"id-{label}", "label": label, "target": f"ssh://worker@{label}:22"} for label in labels]
        self.changes: list[list[str]] = []
        self.down = False

    def __call__(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if argv == list(machine.LIST):
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.saved), "")
        if self.down:
            return subprocess.CompletedProcess(argv, 1, "", "herdr is away")
        assert argv[:3] == ["herdr", "machine", "rename"]
        if len(argv) != 6 or argv[4] != "--label":
            return subprocess.CompletedProcess(argv, 2, "", "usage: herdr machine rename <profile-id> --label <label>")
        self.changes.append(argv)
        next(entry for entry in self.saved if entry["id"] == argv[3])["label"] = argv[5]
        return subprocess.CompletedProcess(argv, 0, "", "")

    def labels(self) -> dict[str, str]:
        return {entry["id"]: entry["label"] for entry in self.saved}


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture
def fleet(redis: Any) -> dict[str, str]:
    """The live fleet: a workstation, a headed machine, a serving pod and a member whose pod is down."""
    ids = {"root": "root"}
    for key, member, shown, ui in (
        ("vm", "swarm-hive-004", "swarm-master", "yes"),
        ("pod", "swarm-hive-003", "swarm-hive-003", "no"),
    ):
        ids[key] = auth.mint(redis, member, PUBLIC)["id"]
        registry.beat(redis, ids[key], {"name": shown})
        registry.update(redis, ids[key], [f"ui={ui}"])
    ids["down"] = auth.mint(redis, "swarm-hive-001", PUBLIC)["id"]
    registry.beat(redis, "root", {"name": "swarm-master"})
    registry.update(redis, "root", ["ui=yes"])
    registry.update(redis, ids["pod"], [f"master-swarms={SLUG}", "max-agents=7"])
    for hive_id in (ids["root"], ids["vm"], ids["pod"]):
        registry.beat(redis, hive_id, {"heartbeat_at": registry.wall_ms()})
    redis.hset(machine.MACHINES, mapping={"10.10.30.150": "swarm-hive-004", "worker-001": "swarm-hive-003"})
    return ids


def shown(redis: Any, hive_id: str) -> dict[str, Any]:
    record = registry.show(redis, hive_id)
    assert record is not None
    return record


def member(redis: Any, hive_id: str) -> dict[str, Any]:
    found = auth.member(redis, hive_id)
    assert found is not None
    return found


@pytest.mark.feature("hive-code-names")
def test_every_hive_gets_one_code_everywhere_and_keeps_the_rest(redis: Any, fleet: dict[str, str]) -> None:
    herdr = Herdr("swarm-hive-003", "swarm-hive-004", "swarm-hive-001", "devbox")
    before = {key: shown(redis, fleet[key]) for key in ("root", "vm", "pod")}
    logins = {key: member(redis, fleet[key])["ledger"] for key in ("vm", "pod", "down")}

    lines = code_names.assign(redis, herdr)

    codes = {key: shown(redis, fleet[key])["name"] for key in ("root", "vm", "pod")}
    codes["down"] = member(redis, fleet["down"])["name"]
    assert all(names.valid(code) for code in codes.values())
    assert len(set(codes.values())) == 4
    for key, old in before.items():
        now = shown(redis, fleet[key])
        assert {**now, "name": None, "made_as": None} == {**old, "name": None, "made_as": None}
    assert {key: member(redis, fleet[key])["ledger"] for key in logins} == logins
    made = {key: shown(redis, fleet[key]).get("made_as") for key in ("root", "vm", "pod")}
    assert made == {"root": "swarm-master", "vm": "swarm-hive-004", "pod": "swarm-hive-003"}
    assert member(redis, fleet["vm"])["name"] == codes["vm"]
    assert member(redis, fleet["pod"])["name"] == codes["pod"]
    assert registry.show(redis, fleet["down"]) is None
    assert redis.hgetall(machine.MACHINES) == {"10.10.30.150": codes["vm"], "worker-001": codes["pod"]}
    assert herdr.labels() == {
        "id-swarm-hive-003": codes["pod"],
        "id-swarm-hive-004": codes["vm"],
        "id-swarm-hive-001": codes["down"],
        "id-devbox": "devbox",
    }
    assert f"hive {fleet['pod']}: swarm-hive-003 is now {codes['pod']}" in lines


@pytest.mark.feature("hive-code-names")
def test_a_rerun_leaves_every_name_alone(redis: Any, fleet: dict[str, str]) -> None:
    herdr = Herdr("swarm-hive-003", "swarm-hive-004", "swarm-hive-001")
    code_names.assign(redis, herdr)
    after = [registry.hives(redis), auth.members(redis), redis.hgetall(machine.MACHINES), herdr.labels()]
    herdr.changes.clear()

    assert code_names.assign(redis, herdr) == ["every hive already has its code"]
    assert [registry.hives(redis), auth.members(redis), redis.hgetall(machine.MACHINES), herdr.labels()] == after
    assert herdr.changes == []


@pytest.mark.feature("hive-code-names")
def test_a_rerun_finishes_a_run_herdr_stopped_with_the_same_codes(redis: Any, fleet: dict[str, str]) -> None:
    herdr = Herdr("swarm-hive-003", "swarm-hive-004", "swarm-hive-001")
    herdr.down = True
    with pytest.raises(auth.HiveError, match="herdr is away"):
        code_names.assign(redis, herdr)
    codes = {hive["id"]: hive["name"] for hive in registry.hives(redis) if names.valid(hive["name"])}
    herdr.down = False

    code_names.assign(redis, herdr)

    assert codes
    assert {hive_id: shown(redis, hive_id)["name"] for hive_id in codes} == codes
    assert herdr.labels()["id-swarm-hive-003"] == shown(redis, fleet["pod"])["name"]
    assert all(names.valid(label) for label in herdr.labels().values())


@pytest.mark.feature("hive-code-names")
def test_an_unowned_counted_herdr_entry_gets_a_code_too(redis: Any) -> None:
    herdr = Herdr("swarm-hive-009", "devbox")
    code_names.assign(redis, herdr)
    assert names.valid(herdr.labels()["id-swarm-hive-009"])
    assert herdr.labels()["id-devbox"] == "devbox"


@pytest.mark.feature("hive-code-names")
def test_an_old_label_of_one_headed_hive_follows_it_and_one_two_hives_share_is_left(redis: Any) -> None:
    registry.beat(redis, "root", {"name": "swarm-master"})
    registry.update(redis, "root", ["ui=yes"])
    herdr = Herdr("swarm-master")
    code_names.assign(redis, herdr)
    assert herdr.labels() == {"id-swarm-master": shown(redis, "root")["name"]}

    for hive_id in ("one", "two"):
        registry.beat(redis, hive_id, {"name": "swarm-master-2"})
        registry.update(redis, hive_id, ["ui=yes"])
    shared = Herdr("swarm-master-2")
    code_names.assign(redis, shared)
    code_names.assign(redis, shared)
    assert shared.labels() == {"id-swarm-master-2": "swarm-master-2"}


@pytest.mark.feature("hive-code-names")
def test_a_dry_run_writes_nothing(redis: Any, fleet: dict[str, str]) -> None:
    herdr = Herdr("swarm-hive-003", "swarm-hive-004", "swarm-hive-001")
    before = [registry.hives(redis), auth.members(redis), redis.hgetall(machine.MACHINES), herdr.labels()]

    lines = code_names.assign(redis, herdr, dry_run=True)

    assert [registry.hives(redis), auth.members(redis), redis.hgetall(machine.MACHINES), herdr.labels()] == before
    assert herdr.changes == []
    assert f"would give hive {fleet['pod']} a code in place of swarm-hive-003" in lines


@pytest.mark.feature("hive-code-names")
def test_a_joined_host_only_brings_its_own_herdr_entries_to_the_stored_codes(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code_names.assign(redis, Herdr())
    stored = [registry.hives(redis), auth.members(redis)]
    monkeypatch.setattr(code_names.scope, "member", lambda: fleet["vm"])
    monkeypatch.setattr(auth, "members", lambda client: pytest.fail("a joined hive reads no member records"))
    herdr = Herdr("swarm-hive-003", "swarm-hive-009", "devbox")

    code_names.assign(redis, herdr)

    assert herdr.labels() == {
        "id-swarm-hive-003": shown(redis, fleet["pod"])["name"],
        "id-swarm-hive-009": "swarm-hive-009",
        "id-devbox": "devbox",
    }
    monkeypatch.undo()
    assert [registry.hives(redis), auth.members(redis)] == stored


@pytest.mark.feature("hive-two-pods-remove-and-rename")
def test_the_terminals_of_two_pods_keep_their_hives_code_and_their_number(redis: Any, fleet: dict[str, str]) -> None:
    herdr = Herdr("swarm-hive-003-0", "swarm-hive-003-1", "swarm-hive-004", "swarm-hive-0030")
    herdr.down = True
    with pytest.raises(auth.HiveError, match="herdr is away"):
        code_names.assign(redis, herdr)
    herdr.down = False

    code_names.assign(redis, herdr)

    code, labels = shown(redis, fleet["pod"])["name"], herdr.labels()
    assert (labels["id-swarm-hive-003-0"], labels["id-swarm-hive-003-1"]) == (f"{code}-0", f"{code}-1")
    assert labels["id-swarm-hive-004"] == shown(redis, fleet["vm"])["name"]
    assert names.valid(labels["id-swarm-hive-0030"]) and labels["id-swarm-hive-0030"] != code
    assert code_names.assign(redis, herdr) == [code_names.DONE]
    assert herdr.labels() == labels


@pytest.mark.feature("hive-two-pods-remove-and-rename")
def test_a_hive_that_carries_a_pod_like_name_gets_its_own_code(redis: Any, fleet: dict[str, str]) -> None:
    own = auth.mint(redis, "swarm-hive-003-1", PUBLIC)["id"]
    herdr = Herdr("swarm-hive-003", "swarm-hive-003-1")

    code_names.assign(redis, herdr)

    assert herdr.labels() == {
        "id-swarm-hive-003": shown(redis, fleet["pod"])["name"],
        "id-swarm-hive-003-1": member(redis, own)["name"],
    }
    assert names.valid(member(redis, own)["name"])


@pytest.mark.feature("hive-two-pods-remove-and-rename")
def test_the_pod_terminals_of_a_hive_no_store_knows_share_one_code(redis: Any) -> None:
    herdr = Herdr("swarm-hive-009-0", "swarm-hive-009-1")

    code_names.assign(redis, herdr)

    first, second = herdr.labels().values()
    assert names.valid(first.removesuffix("-0"))
    assert second == f"{first.removesuffix('-0')}-1"


@pytest.mark.feature("hive-two-pods-remove-and-rename")
def test_a_joined_host_keeps_the_pod_number_and_leaves_a_hive_named_like_a_pod(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code_names.assign(redis, Herdr())
    registry.beat(redis, "late", {"name": "swarm-hive-003-1"})
    registry.update(redis, "late", ["ui=no"])
    monkeypatch.setattr(code_names.scope, "member", lambda: fleet["vm"])
    monkeypatch.setattr(auth, "members", lambda client: pytest.fail("a joined hive reads no member records"))
    herdr = Herdr("swarm-hive-003-0", "swarm-hive-003-1")

    code_names.assign(redis, herdr)

    assert herdr.labels() == {
        "id-swarm-hive-003-0": f"{shown(redis, fleet['pod'])['name']}-0",
        "id-swarm-hive-003-1": "swarm-hive-003-1",
    }


@pytest.mark.feature("hive-code-names")
def test_the_command_prints_each_change(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    herdr = Herdr("swarm-hive-003")
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(machine.subprocess, "run", herdr)
    assert cli.main(["code-names", "--dry-run"]) == 0
    assert "would give hive root a code in place of swarm-master" in capsys.readouterr().out
    assert cli.main(["code-names"]) == 0
    assert f"swarm-hive-003 is now {shown(redis, fleet['pod'])['name']}" in capsys.readouterr().out


@pytest.mark.feature("hive-code-names")
def test_a_renamed_hive_still_raises_its_rollout_halt(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code_names.assign(redis, Herdr())
    lease = {"spec": {"holderIdentity": "swarm-hive-003/swarm-hive-003"}}
    monkeypatch.setattr(rollout_halts, "_lease", lambda namespace, name: lease)
    monkeypatch.setattr(rollout_halts, "expired", lambda spec, now: True)
    environ = {rollout_halts.ENV: "default/roll"}
    assert rollout_halts.halted(RedisStore(redis), SLUG, environ) == [
        {"namespace": "default", "name": "roll", "holder": "swarm-hive-003/swarm-hive-003"}
    ]


@pytest.mark.feature("hive-code-names")
@pytest.mark.parametrize("given", ["id", "code", "old name"])
def test_a_renamed_hive_is_removed_with_the_files_it_was_made_under(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch, given: str
) -> None:
    code_names.assign(redis, Herdr())
    code = shown(redis, fleet["pod"])["name"]
    plans: list[remove.Plan] = []
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(remove, "remove", lambda store, bao, plan, host: plans.append(plan) or [])
    named = {"id": fleet["pod"], "code": code, "old name": "swarm-hive-003"}[given]

    assert cli.main(["remove", named, "--dry-run"]) == 0

    [plan] = plans
    assert (plan.hive, plan.label, plan.made_as) == (fleet["pod"], code, "swarm-hive-003")
    assert plan.bao_path == "k8s/agentihooks-hive-swarm-hive-003"


@pytest.mark.feature("hive-code-names")
def test_a_removal_deletes_the_manifests_of_the_name_the_hive_was_made_under() -> None:
    owned = "k8s/manifests/swarm-hive-003/hive.yaml"
    other = "k8s/manifests/hive-jr63/hive.yaml"

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        listing = "#@ file: k8s/manifests/${name}/hive.yaml\nx: 1\n" if "-H" in argv else f"{owned}\n{other}\n"
        return subprocess.CompletedProcess(argv, 0, listing, "")

    plan = remove.Plan("m1", "hive-jr63", "k8s/x", dry_run=True, made_as="swarm-hive-003")
    [line] = remove.unmanifest(plan, run)
    assert owned in line and other not in line


@pytest.mark.feature("hive-code-names")
def test_a_renamed_hive_is_invited_again_under_its_code_and_its_own_record(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code_names.assign(redis, Herdr())
    code = shown(redis, fleet["pod"])["name"]
    requests: list[invite.Request] = []
    monkeypatch.setenv("OPENBAO_URL", "https://bao.test")
    monkeypatch.setenv("OPENBAO_TOKEN", "token")
    monkeypatch.delenv("AGENTIHOOKS_NATS_SIGNER", raising=False)
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(invite, "invite", lambda client, bao, request, url: requests.append(request) or "invited")
    for label in (code, "swarm-hive-003"):
        assert cli.main(["invite", label]) == 0
    assert [(request.label, request.path) for request in requests] == [
        (code, "k8s/agentihooks-hive-swarm-hive-003"),
        (code, "k8s/agentihooks-hive-swarm-hive-003"),
    ]


@pytest.mark.feature("hive-code-names")
def test_the_check_names_every_old_name_and_a_herdr_code_no_hive_holds(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    herdr = Herdr("swarm-hive-003", "swarm-hive-001", "devbox")
    before = code_names.outside(redis, herdr)
    assert {"hive root is named swarm-master", "herdr holds swarm-hive-003"} <= set(before)
    assert "the page shows swarm-hive-003" in before

    code_names.assign(redis, herdr)
    assert code_names.outside(redis, herdr) == []

    herdr.saved.append({"id": "id-other", "label": "hive-zz99", "target": "ssh://worker@other:22"})
    assert code_names.outside(redis, herdr) == ["herdr holds hive-zz99, a code no hive carries"]

    monkeypatch.setattr(code_names.scope, "member", lambda: fleet["vm"])
    monkeypatch.setattr(auth, "members", lambda client: pytest.fail("a joined hive reads no member records"))
    assert code_names.outside(redis, herdr) == []


@pytest.mark.feature("hive-code-names")
@pytest.mark.parametrize(
    ("found", "code", "printed"),
    [
        ([], 0, "every live hive, page row and herdr entry carries its code\n"),
        (["hive root is named one", "herdr holds two"], 1, "hive root is named one\nherdr holds two\n"),
    ],
)
def test_the_check_prints_each_name_outside_the_rule_and_is_red_with_one(
    redis: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    found: list[str],
    code: int,
    printed: str,
) -> None:
    from scripts.swarm import store

    asked: list[tuple[Any, Any]] = []

    def outside(client: Any, run: Any) -> list[str]:
        asked.append((client, run))
        return found

    monkeypatch.setattr(store, "redis_client", lambda: redis)
    monkeypatch.setattr(code_names, "outside", outside)
    assert code_names.main() == code
    assert asked == [(redis, subprocess.run)]
    assert capsys.readouterr().out == printed


@pytest.mark.feature("hive-code-names")
def test_a_hive_that_moved_is_removed_with_the_files_its_worker_last_started_under(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code_names.assign(redis, Herdr())
    registry.update(redis, fleet["pod"], ["made-as=swarm-hive-moved"])
    plans: list[remove.Plan] = []
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(remove, "remove", lambda store, bao, plan, host: plans.append(plan) or [])

    assert cli.main(["remove", fleet["pod"], "--dry-run"]) == 0

    assert [plan.release for plan in plans] == ["swarm-hive-moved"]


@pytest.mark.feature("hive-code-names")
@pytest.mark.parametrize("argv", [["revoke"], ["end-logins", "--until", "1"]])
def test_a_renamed_hive_is_ended_by_its_old_name(
    redis: Any, fleet: dict[str, str], monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    code_names.assign(redis, Herdr())
    ended: list[str] = []
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli, "_signer", lambda: None)
    monkeypatch.setattr(cli, "_unlist", lambda member: [])
    monkeypatch.setattr(auth, "user_left", lambda client, member: "")
    monkeypatch.setattr(nats_grant, "retire", lambda client, signer, member, end: (ended.append(member) or [], None))
    monkeypatch.setattr(nats_grant, "end_logins", lambda client, signer, member, until: ended.append(member) or "")

    for given in ("swarm-hive-003", shown(redis, fleet["pod"])["name"], fleet["pod"]):
        assert cli.main([*argv, given]) == 0

    assert ended == [fleet["pod"]] * 3
