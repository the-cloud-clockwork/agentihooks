import io
import json
import subprocess
import urllib.error
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts import openbao_kv
from scripts.handoff import transfers
from scripts.handoff.transfers import first_next
from scripts.hive import (
    auth,
    cli,
    create,
    create_github,
    create_render,
    handoff_order,
    join_report,
    machine,
    registry,
    remove,
)
from scripts.hive.placement import choose, place_master
from scripts.inbox import exits
from scripts.inbox.seats import SeatRegistry
from scripts.inbox.store import InboxStore
from scripts.storage.errors import StoreSilent
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger.ledger_workspace import folder

TARGET = "ssh://worker@10.10.30.207:2222"
SLUG = "demo"
SEAT = f"eng-1@{SLUG}"
PR = "https://github.com/the-cloud-clockwork/antoncore/pull/9"
TREE = [
    "k8s/argocd/apps/agentihooks-hive-anton-9.yaml",
    "k8s/argocd/apps/agentihooks-hive-anton-90.yaml",
    "k8s/manifests/agentihooks-hive-anton-9/hive.yaml",
    "k8s/values-overlays/agentihooks-hive-anton-9/values.yaml",
    "k8s/manifests/agentihooks-hive-anton-2/hive.yaml",
]
OWNED = [TREE[0], TREE[2], TREE[3]]
TEMPLATE = (
    "# One worker hive.\n"
    "#@ file: k8s/argocd/apps/${name}.yaml\nkind: Application\n"
    "#@ file: k8s/values-overlays/${name}/values.yaml\nhive: ${name}\n"
    "#@ file: k8s/manifests/${name}/hive.yaml\nkind: ExternalSecret\n"
    "#@ file: k8s/manifests/${name}/ssh-lan.yaml\nkind: Service\n"
)
TEMPLATE_READ = [
    "gh",
    "api",
    "-H",
    create_github.RAW,
    f"repos/the-cloud-clockwork/antoncore/contents/{create_render.TEMPLATE_PATH}?ref=dev",
]
READS = [
    list(machine.LIST),
    list(machine.LIST),
    TEMPLATE_READ,
    ["gh", "api", "repos/the-cloud-clockwork/antoncore/git/trees/dev?recursive=1", "--jq", remove.TREE],
]
STOP = (
    "for unit in agentihooks-hive.service agentihooks-scheduler.service; do "
    'if test -f "$HOME/.config/systemd/user/$unit"; then systemctl --user disable --now "$unit" || exit 1; '
    'echo "$unit"; fi; done'
)
STEP_TITLES = ["drain", "host", "member", "signer", "herdr", "herdr", "registry", "registry", "registry"]


class Swarm:
    def __init__(self, redis):
        self.redis = redis
        self.rows = []
        self.handoffs = {}
        self.envelopes = {}

    def key(self, slug, *parts):
        return ":".join(["swarm", slug, *parts])

    def handoff(self, slug, task):
        return self.handoffs.get((slug, task), ("", ""))[0]

    def handoff_envelope(self, slug, task):
        return self.envelopes.get((slug, task))

    def put_handoff(self, slug, task, text, seat="", envelope=None):
        self.handoffs[(slug, task)] = (text, seat)
        self.envelopes[(slug, task)] = envelope

    def slugs(self):
        return [SLUG] if self.rows else []

    def agents(self, slug):
        return list(self.rows) if slug == SLUG else []

    def put_agent(self, slug, agent):
        self.rows = [row for row in self.rows if row.name != agent.name] + [agent]

    def drop_agent(self, slug: str, name: str) -> bool:
        if slug != SLUG:
            return False
        self.rows = [row for row in self.rows if row.name != name]
        return True

    def claimant(self, slug: str, task: str) -> str | None:
        return self.redis.get(self.key(slug, "claim", task))

    def claim_generation(self, slug: str, task: str) -> int:
        return int(self.redis.get(self.key(slug, "claim", task, "generation")) or 0)

    def refund_held_claim(self, slug: str, task: str, agent: str, generation: int) -> bool:
        self.redis.hset(self.key(slug, "refunded"), task, f"{agent}:{generation}")
        return True

    def release(self, slug: str, task: str, agent: str) -> bool:
        if self.claimant(slug, task) != agent:
            return False
        return bool(self.redis.delete(self.key(slug, "claim", task)))


class Ledger:
    def __init__(self, rows: tuple[dict, ...] | list[dict] = ()) -> None:
        self.rows = {row["id"]: dict(row) for row in rows}
        self.updates = []

    def task(self, slug: str, task_id: str) -> dict | None:
        return self.rows.get(task_id) if slug == SLUG else None

    def update_task(self, slug: str, task_id: str, fields: dict, if_state: tuple[str, ...] = ()) -> None:
        if slug != SLUG:
            return
        self.updates.append((task_id, fields, if_state))
        self.rows[task_id].update(fields)


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    return Swarm(StoreDouble())


class Bao:
    def __init__(self, status=200):
        self.status = status
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request.get_method(), request.full_url))
        if self.status != 200:
            raise urllib.error.HTTPError(request.full_url, self.status, "x", {}, io.BytesIO(b'{"errors": []}'))
        return io.BytesIO(b"")


class Run:
    def __init__(self, machines=(), tree=()):
        self.machines = list(machines)
        self.tree = list(tree)
        self.calls = []
        self.inputs = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs["timeout"]))
        self.inputs.append(kwargs.get("input"))
        if argv == list(machine.LIST):
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.machines), "")
        if argv[:2] == ["herdr", "machine"] and argv[2] == "remove":
            self.machines = [saved for saved in self.machines if saved["id"] != argv[3]]
        if argv == TEMPLATE_READ:
            return subprocess.CompletedProcess(argv, 0, TEMPLATE, "")
        if argv[:2] == ["gh", "api"] and argv[2].endswith("?recursive=1"):
            return subprocess.CompletedProcess(argv, 0, "".join(f"{path}\n" for path in self.tree), "")
        if argv[:3] == ["gh", "pr", "create"]:
            return subprocess.CompletedProcess(argv, 0, f"{PR}\n", "")
        if argv[:3] == ["gh", "pr", "merge"]:
            self.tree = [path for path in self.tree if "anton-9" not in path]
        return subprocess.CompletedProcess(argv, 0, "sha\n" if argv[:2] == ["gh", "api"] else "", "")


class Clock:
    def __init__(self, store, member, leave_after):
        self.store, self.member, self.leave_after = store, member, leave_after
        self.now = 0.0
        self.slept = 0

    def sleep(self, seconds):
        self.slept += 1
        self.now += seconds
        if self.slept == self.leave_after:
            for agent in self.store.agents(SLUG):
                self.store.put_agent(SLUG, replace(agent, state="finished"))

    def __call__(self):
        return self.now


def _member(store, name="anton-9"):
    grant = auth.mint(store.redis, name)
    member = grant["id"]
    registry.update(store.redis, member, ["ui=no"])
    store.redis.set(f"{registry.key(member)}:sessions", "{}")
    store.redis.hset(f"{registry.key(member)}:join-reports", "e1", "{}")
    return member


def _agent(store, member):
    agent = AgentRecord("engineer@1", "eng", "t1", seat=SEAT, hive=member, state="working")
    store.put_agent(SLUG, agent)


def _host(clock: Any, run: Callable, tmp_path: Path, ledger: Ledger | None = None) -> remove.Host:
    known = tmp_path / "known_hosts"
    known.write_text("[10.10.30.207]:2222 ssh-ed25519 AAAA\n")
    opened = ledger or Ledger()
    return remove.Host(
        run=run,
        sleep=clock.sleep,
        clock=clock,
        wall=lambda: 1793.5,
        known_hosts=known,
        home=tmp_path,
        ledger=lambda: opened,
        worktrees=tmp_path / "worktrees",
    )


def _created(store, tmp_path, name="anton-9"):
    store.redis.hset(machine.MACHINES, mapping={"worker-009": name, "worker-001": "swarm-hive-001"})
    (tmp_path / create.STATE_FILE).write_text(json.dumps({"name": name, "finished": True}))


def _hive(hive_id, **fields):
    record = {
        "id": hive_id,
        "ui": "no",
        "ephemeral": "no",
        "excluded": [],
        "prefer": {},
        "max_agents": 5,
        "agents": 0,
        "room": 5,
        "slots": [{"harness": "claude", "account": "a", "kind": "subscription"}],
        "repos": ["r"],
        "interactive": {},
        "master_login": {},
        "heartbeat_at": 1000,
    }
    return {**record, **fields}


def test_a_draining_hive_takes_no_agent_and_no_master():
    login = {"master_login": {"claude": "a"}}
    hives = [_hive("gone", draining="yes", prefer={"eng": 1}, **login), _hive("kept", **login)]
    assert choose("eng", "claude", "a", "subscription", "r", hives, 1000).hive == "kept"
    assert place_master("claude", "", "r", hives, 1000).hive == "kept"
    assert registry.parse(["draining=yes"]) == {"draining": "yes"}


def _removal(store, tmp_path):
    member = _member(store)
    _agent(store, member)
    _created(store, tmp_path)
    run = Run([{"id": "p7", "label": "anton-9", "target": TARGET}, {"id": "p2", "label": "other", "target": "x"}], TREE)
    bao = openbao_kv.OpenBao("https://bao.example", "t", opener=Bao())
    return member, run, bao, remove.Plan(member, "anton-9", "k8s/agentihooks-hive-anton-9", wait_s=600)


def _written(store, tmp_path):
    keys = {key: store.redis.type(key) for key in store.redis.keys("*")}
    return keys, sorted(path.name for path in tmp_path.iterdir())


def test_remove_runs_every_step_in_order_and_deletes_the_hive_everywhere(store: Any, tmp_path: Path) -> None:
    member, run, bao, plan = _removal(store, tmp_path)
    known = str(tmp_path / "known_hosts")

    done = remove.remove(store, bao, plan, _host(Clock(store, member, 2), run, tmp_path))

    assert done == [
        f"drain: drained {member}: 1 agents ordered to hand off; 0 handed off: none; 0 claims released: none; 0 agents retired: none",
        f"host: {TARGET} has no agentihooks user service to stop",
        f"member: revoked member {member}",
        f"signer: {remove.NO_SIGNER}",
        "herdr: removed herdr machine anton-9: hive removed",
        "herdr: removed the host key of [10.10.30.207]:2222",
        f"registry: deleted 3 registry records of {member}",
        "registry: released the hive name anton-9 of node worker-009",
        "registry: deleted the hive create state of anton-9",
        f"manifests: opened pull request {PR} deleting {', '.join(OWNED)}; it merges once its checks pass",
        "openbao: deleted OpenBao secret/k8s/agentihooks-hive-anton-9",
    ]
    assert [item.text for item in _orders(store, "engineer@1")] == [remove.ORDER.format(hive=member, slug=SLUG)]
    assert not auth.member(store.redis, member)
    assert member not in store.redis.smembers(registry.INDEX)
    assert not store.redis.keys(f"{registry.key(member)}*")
    assert store.redis.hgetall(machine.MACHINES) == {"worker-001": "swarm-hive-001"}
    assert not (tmp_path / create.STATE_FILE).exists()
    commands = [argv[:4] for argv, _ in run.calls]
    assert commands.index(["herdr", "machine", "remove", "p7"]) < commands.index(["gh", "pr", "create", "-R"])
    repo, message = "the-cloud-clockwork/antoncore", "Remove worker hive anton-9\n\nOpened by agentihooks hive remove."
    posted = ["--input", "-", "--jq", ".sha"]
    assert [argv for argv, _ in run.calls if argv[0] == "gh"] == [
        *READS[2:],
        ["gh", "pr", "list", "-R", repo, "--head", "remove-anton-9", "--state", "all", "--json", "url,state"]
        + ["--jq", '[.[] | select(.state != "CLOSED")][0].url // ""'],
        ["gh", "api", f"repos/{repo}/git/ref/heads/dev", "--jq", ".object.sha"],
        ["gh", "api", f"repos/{repo}/git/commits/sha", "--jq", ".tree.sha"],
        ["gh", "api", "-X", "POST", f"repos/{repo}/git/trees", *posted],
        ["gh", "api", "-X", "POST", f"repos/{repo}/git/commits", *posted],
        ["gh", "api", "-X", "POST", f"repos/{repo}/git/refs", *posted],
        ["gh", "pr", "create", "-R", repo, "--base", "dev", "--head", "remove-anton-9"]
        + ["--title", "Remove worker hive anton-9", "--body", message],
        ["gh", "pr", "merge", PR, "--squash", "--auto"],
    ]
    assert (["ssh-keygen", "-R", "[10.10.30.207]:2222", "-f", known], machine.SSH_TIMEOUT_S) in run.calls
    tree = next(json.loads(body) for body in run.inputs if body and "base_tree" in body)["tree"]
    assert tree == [{"path": path, "mode": "100644", "type": "blob", "sha": None} for path in OWNED]
    assert bao.opener.requests == [("DELETE", "https://bao.example/v1/secret/metadata/k8s/agentihooks-hive-anton-9")]


def test_a_rerun_after_a_completed_remove_writes_nothing_and_succeeds(store: Any, tmp_path: Path) -> None:
    member, run, bao, plan = _removal(store, tmp_path)
    host = _host(Clock(store, member, 2), run, tmp_path)
    remove.remove(store, bao, plan, host)
    bao.opener.status = 404
    before, calls = _written(store, tmp_path), len(run.calls)

    again = remove.remove(store, bao, plan, host)

    assert again == [
        f"drain: drained {member}: 0 agents ordered to hand off; 0 handed off: none; 0 claims released: none; 0 agents retired: none",
        "host: herdr holds no machine anton-9, so there is no SSH route to stop its services on",
        f"member: {member} holds no member credential",
        f"signer: {remove.NO_SIGNER}",
        "herdr: herdr holds no machine anton-9",
        f"registry: deleted 0 registry records of {member}",
        "manifests: the-cloud-clockwork/antoncore dev holds no manifests of hive anton-9",
        "openbao: deleted OpenBao secret/k8s/agentihooks-hive-anton-9",
    ]
    assert _written(store, tmp_path) == before
    assert [argv for argv, _ in run.calls[calls:]] == READS
    assert len(_orders(store, "engineer@1")) == 1


def test_a_rerun_by_name_after_a_remove_that_failed_midway_finishes_on_the_real_name(store, tmp_path):
    member, run, bao, plan = _removal(store, tmp_path)
    failing = [True]

    def flaky(argv, **kwargs):
        if failing and argv[:2] == ["gh", "api"] and argv[2].endswith("?recursive=1"):
            failing.clear()
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        return run(argv, **kwargs)

    host = _host(Clock(store, member, 2), flaky, tmp_path)
    with pytest.raises(auth.HiveError, match="boom"):
        remove.remove(store, bao, plan, host)
    assert bao.opener.requests == []

    hive, label = remove.resolve(store.redis, "anton-9")
    again = remove.remove(store, bao, replace(plan, hive=hive, label=label), host)

    assert (hive, label) == ("anton-9", "anton-9")
    assert again[-2:] == [
        f"manifests: opened pull request {PR} deleting {', '.join(OWNED)}; it merges once its checks pass",
        "openbao: deleted OpenBao secret/k8s/agentihooks-hive-anton-9",
    ]


def test_a_refused_auto_merge_waits_for_the_required_checks_then_squash_merges(store: Any, tmp_path: Path) -> None:
    member, run, bao, plan = _removal(store, tmp_path)
    rollups = iter(["PENDING", "SUCCESS"])
    states = iter(["OPEN", "MERGED"])
    rules = ["gh", "api", "repos/the-cloud-clockwork/antoncore/rules/branches/dev", "--jq", create_github.REQUIRED]

    def refused(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv == ["gh", "pr", "merge", PR, "--squash", "--auto"]:
            return subprocess.CompletedProcess(argv, 1, "", "GraphQL: Auto merge is not allowed for this repository")
        if argv == rules:
            return subprocess.CompletedProcess(argv, 0, '["unit"]\n', "")
        if argv == ["gh", "pr", "view", PR, "--json", "statusCheckRollup"]:
            checks = [{"name": "unit", "conclusion": next(rollups)}, {"name": "optional", "conclusion": "FAILURE"}]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"statusCheckRollup": checks}), "")
        if argv == ["gh", "pr", "view", PR, "--json", "state", "--jq", ".state"]:
            return subprocess.CompletedProcess(argv, 0, f"{next(states)}\n", "")
        return run(argv, **kwargs)

    clock = Clock(store, member, 2)
    done = remove.remove(store, bao, plan, _host(clock, refused, tmp_path))

    assert f"manifests: opened pull request {PR} deleting {', '.join(OWNED)} and merged it" in done
    assert next(states, "read") == "read"
    assert clock.slept == 4
    merges = [argv for argv, _ in run.calls if argv[:3] == ["gh", "pr", "merge"]]
    assert merges == [["gh", "pr", "merge", PR, "--squash"]]


def test_a_removal_whose_checks_never_pass_times_out_naming_its_pull_request(store: Any, tmp_path: Path) -> None:
    member, run, bao, plan = _removal(store, tmp_path)

    def pending(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv[:3] == ["gh", "pr", "merge"]:
            return subprocess.CompletedProcess(argv, 1, "", "GraphQL: Auto merge is not allowed for this repository")
        if argv[:3] == ["gh", "api", "repos/the-cloud-clockwork/antoncore/rules/branches/dev"]:
            return subprocess.CompletedProcess(argv, 0, '["unit"]\n', "")
        if argv[:4] == ["gh", "pr", "view", PR]:
            rollup = {"statusCheckRollup": [{"name": "unit", "conclusion": None}]}
            return subprocess.CompletedProcess(argv, 0, json.dumps(rollup), "")
        return run(argv, **kwargs)

    clock = Clock(store, member, 2)
    with pytest.raises(auth.HiveError) as timed_out:
        remove.remove(store, bao, replace(plan, merge_s=60), _host(clock, pending, tmp_path))

    assert str(timed_out.value) == (
        f"timed out after 60s waiting for pull request {PR} checks to pass; rerun hive remove to resume"
    )
    assert clock.slept == 6


def test_a_removal_that_never_merges_times_out_naming_the_merge(store: Any, tmp_path: Path) -> None:
    member, run, bao, plan = _removal(store, tmp_path)

    def open_forever(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv == ["gh", "pr", "merge", PR, "--squash", "--auto"]:
            return subprocess.CompletedProcess(argv, 1, "", "GraphQL: Auto merge is not allowed for this repository")
        if argv[:3] == ["gh", "api", "repos/the-cloud-clockwork/antoncore/rules/branches/dev"]:
            return subprocess.CompletedProcess(argv, 0, '["unit"]\n', "")
        if argv == ["gh", "pr", "view", PR, "--json", "statusCheckRollup"]:
            rollup = {"statusCheckRollup": [{"name": "unit", "conclusion": "SUCCESS"}]}
            return subprocess.CompletedProcess(argv, 0, json.dumps(rollup), "")
        if argv == ["gh", "pr", "view", PR, "--json", "state", "--jq", ".state"]:
            return subprocess.CompletedProcess(argv, 0, "OPEN\n", "")
        return run(argv, **kwargs)

    with pytest.raises(auth.HiveError) as timed_out:
        remove.remove(store, bao, replace(plan, merge_s=30), _host(Clock(store, member, 2), open_forever, tmp_path))

    assert (
        str(timed_out.value)
        == f"timed out after 30s waiting for pull request {PR} to merge; rerun hive remove to resume"
    )


@pytest.mark.parametrize("label", ["swarm-hive-003", "gpu-1"])
def test_remove_lists_exactly_the_manifests_hive_create_wrote(label: str) -> None:
    written = sorted(create_render.render(TEMPLATE, create_render.Hive(label, "r", 2222, "worker-001", "10.0.0.1")))
    neighbours = [f"k8s/argocd/apps/{label}0.yaml", f"k8s/manifests/{label}-old/hive.yaml", "k8s/manifests/x/a.yaml"]
    run = Run(tree=[*neighbours, *written])
    plan = remove.Plan("m", label, f"k8s/agentihooks-hive-{label}", dry_run=True)

    lines = remove.unmanifest(plan, run)

    assert lines == [
        f"would open a pull request into the-cloud-clockwork/antoncore dev deleting {', '.join(written)} "
        "and merge it once its checks pass"
    ]
    assert [argv for argv, _ in run.calls] == READS[2:]


def test_remove_still_finds_the_prefixed_layout_of_older_hives() -> None:
    old = [
        "k8s/manifests/agentihooks-hive-anton-2/hive.yaml",
        "k8s/argocd/apps/agentihooks-hive-anton-2.yaml",
        "k8s/values-overlays/agentihooks-hive-anton-2/values.yaml",
    ]
    run = Run(tree=[*TREE, *old[1:]])

    lines = remove.unmanifest(remove.Plan("m", "anton-2", "k8s/agentihooks-hive-anton-2", dry_run=True), run)

    assert lines == [
        "would open a pull request into the-cloud-clockwork/antoncore dev deleting "
        f"{', '.join(old)} and merge it once its checks pass"
    ]


def test_a_removal_pull_request_closed_unmerged_fails_at_once(store: Any, tmp_path: Path) -> None:
    member, run, bao, plan = _removal(store, tmp_path)

    def closed(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv[:3] == ["gh", "pr", "merge"] and "--auto" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "GraphQL: Auto merge is not allowed for this repository")
        if argv[:3] == ["gh", "api", "repos/the-cloud-clockwork/antoncore/rules/branches/dev"]:
            return subprocess.CompletedProcess(argv, 0, "[]\n", "")
        if argv == ["gh", "pr", "view", PR, "--json", "statusCheckRollup"]:
            rollup = {"statusCheckRollup": [{"name": "unit", "conclusion": "SUCCESS"}]}
            return subprocess.CompletedProcess(argv, 0, json.dumps(rollup), "")
        if argv == ["gh", "pr", "view", PR, "--json", "state", "--jq", ".state"]:
            return subprocess.CompletedProcess(argv, 0, "CLOSED\n", "")
        return run(argv, **kwargs)

    clock = Clock(store, member, 2)
    with pytest.raises(auth.HiveError) as stopped:
        remove.remove(store, bao, plan, _host(clock, closed, tmp_path))

    assert str(stopped.value) == f"pull request {PR} was closed without merging; rerun hive remove to open a new one"
    assert clock.slept == 2


def test_a_removal_with_failed_checks_names_hive_remove(store: Any, tmp_path: Path) -> None:
    member, run, bao, plan = _removal(store, tmp_path)

    def failed(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        if argv[:3] == ["gh", "pr", "merge"]:
            return subprocess.CompletedProcess(argv, 1, "", "GraphQL: Auto merge is not allowed for this repository")
        if argv[:3] == ["gh", "api", "repos/the-cloud-clockwork/antoncore/rules/branches/dev"]:
            return subprocess.CompletedProcess(argv, 0, '["unit"]\n', "")
        if argv[:4] == ["gh", "pr", "view", PR]:
            rollup = {"statusCheckRollup": [{"name": "unit", "conclusion": "FAILURE"}]}
            return subprocess.CompletedProcess(argv, 0, json.dumps(rollup), "")
        return run(argv, **kwargs)

    with pytest.raises(auth.HiveError) as stopped:
        remove.remove(store, bao, plan, _host(Clock(store, member, 2), failed, tmp_path))

    assert str(stopped.value) == f"pull request {PR} has failed checks: unit; fix them and rerun hive remove"


def test_the_drain_names_every_agent_it_waits_for_and_every_agent_that_handed_off(store, tmp_path):
    member = _member(store)
    plan = remove.Plan(member, "anton-9", "p", dry_run=True)
    host = _host(Clock(store, member, 1), Run(), tmp_path)
    wait = f"would stop placement on {member} and wait up to 3600 seconds for"
    assert remove.drain(store, plan, host) == [f"{wait} no agents to hand off"]
    _agent(store, member)
    store.put_agent(SLUG, AgentRecord("engineer@2", "eng", "t2", seat="eng-2@demo", hive=member, state="working"))

    assert remove.drain(store, plan, host) == [f"{wait} engineer@1, engineer@2 to hand off"]
    assert remove.drain(store, replace(plan, dry_run=False), host) == [
        f"drained {member}: 2 agents ordered to hand off; 0 handed off: none; 0 claims released: none; 0 agents retired: none"
    ]


def test_a_hive_remove_drain_records_its_owner_reason_and_deadline(store, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@1")
    member = _member(store)
    plan = remove.Plan(member, "anton-9", "p", wait_s=600)

    remove.drain(store, plan, _host(Clock(store, member, 1), Run(), tmp_path))

    record = registry.show(store.redis, member)
    assert record is not None
    [entry] = record["drains"]
    assert (entry["draining"], entry["owner"], entry["reason"], entry["deadline_at"]) == (
        "yes",
        "engineer@1",
        "hive remove",
        2_393_500,
    )


def test_a_dry_run_prints_every_step_first_and_writes_nothing(store: Any, tmp_path: Path) -> None:
    member, run, bao, plan = _removal(store, tmp_path)
    host = _host(Clock(store, member, 99), run, tmp_path)
    before = _written(store, tmp_path)

    shown = remove.remove(store, bao, replace(plan, dry_run=True), host)

    assert shown == [
        f"drain: would stop placement on {member} and wait up to 600 seconds for engineer@1 to hand off",
        f"host: would stop and disable agentihooks-hive.service and agentihooks-scheduler.service where installed on {TARGET}",
        f"member: would revoke member {member}",
        f"signer: {remove.NO_SIGNER}",
        "herdr: would remove herdr machine anton-9 and the host key of [10.10.30.207]:2222",
        f"registry: would delete 3 registry records of {member}",
        "registry: would release the hive name anton-9 of node worker-009",
        "registry: would delete the hive create state of anton-9",
        f"manifests: would open a pull request into the-cloud-clockwork/antoncore dev deleting {', '.join(OWNED)} "
        "and merge it once its checks pass",
        "openbao: would delete OpenBao secret/k8s/agentihooks-hive-anton-9",
        "dry run of hive remove anton-9: nothing written",
    ]
    assert _written(store, tmp_path) == before
    assert "draining" not in registry.show(store.redis, member)
    assert [argv for argv, _ in run.calls] == READS
    assert bao.opener.requests == []
    assert _orders(store, "engineer@1") == []


@pytest.mark.feature("hive-remove-stops-host-services")
def test_remove_of_a_machine_hive_stops_and_disables_its_services_over_its_ssh_route_first(
    store: Any, tmp_path: Path
) -> None:
    member, run, bao, plan = _removal(store, tmp_path)
    stopping = ["ssh", "-o", "BatchMode=yes", TARGET, STOP]

    def machine_hive(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        done = run(argv, **kwargs)
        if argv == stopping:
            return subprocess.CompletedProcess(argv, 0, "agentihooks-hive.service\nagentihooks-scheduler.service\n", "")
        return done

    done = remove.remove(store, bao, plan, _host(Clock(store, member, 2), machine_hive, tmp_path))

    assert done[1] == f"host: stopped and disabled agentihooks-hive.service, agentihooks-scheduler.service on {TARGET}"
    assert [line.split(":")[0] for line in done] == [*STEP_TITLES, "manifests", "openbao"]
    assert (stopping, machine.SSH_TIMEOUT_S) in run.calls
    commands = [argv for argv, _ in run.calls]
    assert commands.index(stopping) < commands.index(["herdr", "machine", "remove", "p7"])
    assert run.inputs[commands.index(stopping)] is None
    assert not auth.member(store.redis, member)


@pytest.mark.feature("dead-pane-watch-reads-past-shell-line")
@pytest.mark.parametrize(
    "units, said",
    [
        ("", f"{TARGET} has no agentihooks user service to stop"),
        ("agentihooks-hive.service\n", f"stopped and disabled agentihooks-hive.service on {TARGET}"),
    ],
)
def test_a_line_the_hive_shell_prints_is_never_a_stopped_service(
    store: Any, tmp_path: Path, units: str, said: str
) -> None:
    member, run, bao, plan = _removal(store, tmp_path)

    def machine_hive(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        done = run(argv, **kwargs)
        if argv[0] == "ssh":
            return subprocess.CompletedProcess(argv, 0, f"[agentienv] loaded 3 env file(s)\n{units}", "")
        return done

    done = remove.remove(store, bao, plan, _host(Clock(store, member, 2), machine_hive, tmp_path))

    assert done[1] == f"host: {said}"


@pytest.mark.feature("hive-remove-stops-host-services")
@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (
            subprocess.CompletedProcess(["ssh"], 255, "", "ssh: connect to host 10.10.30.207 port 2222: timed out\n"),
            "ssh exited 255: ssh: connect to host 10.10.30.207 port 2222: timed out",
        ),
        (subprocess.TimeoutExpired("ssh", 60), "ssh failed (Command 'ssh' timed out after 60 seconds)"),
    ],
    ids=["refused", "timed-out"],
)
def test_an_unreachable_host_is_named_and_every_other_step_still_runs(
    store: Any, tmp_path: Path, answer: "subprocess.CompletedProcess[str] | subprocess.TimeoutExpired", error: str
) -> None:
    member, run, bao, plan = _removal(store, tmp_path)

    def unreachable(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        done = run(argv, **kwargs)
        if argv[0] != "ssh":
            return done
        if isinstance(answer, subprocess.TimeoutExpired):
            raise answer
        return answer

    done = remove.remove(store, bao, plan, _host(Clock(store, member, 2), unreachable, tmp_path))

    assert done[1] == (
        f"host: could not stop the services on {TARGET} ({error}); "
        "stop and disable agentihooks-hive.service and agentihooks-scheduler.service there by hand"
    )
    assert [line.split(":")[0] for line in done] == [*STEP_TITLES, "manifests", "openbao"]
    assert not auth.member(store.redis, member)
    assert ["herdr", "machine", "remove", "p7"] in [argv for argv, _ in run.calls]


def _pods(store: Any, labels: tuple[str, ...]) -> tuple[remove.Plan, Run]:
    member = _member(store, "hive-jr63")
    saved = [{"id": label, "label": label, "target": f"ssh://worker@{label}:22"} for label in labels]
    return remove.Plan(member, "hive-jr63", "k8s/hive-jr63", wait_s=30), Run(saved)


def _reached(run: Run) -> list[str]:
    return [argv[3] for argv, _ in run.calls if argv[0] == "ssh"]


@pytest.mark.feature("hive-two-pods-remove-and-rename")
@pytest.mark.parametrize("down", [None, "ssh://worker@hive-jr63-0:22"], ids=["both-up", "one-unreachable"])
def test_a_removed_hive_of_two_pods_stops_the_services_of_both(store: Any, tmp_path: Path, down: str | None) -> None:
    plan, run = _pods(store, ("hive-jr63-0", "hive-jr63-1", "hive-jr64-0", "devbox"))

    def answer(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        done = run(argv, **kwargs)
        if argv[0] != "ssh":
            return done
        code = 255 if argv[3] == down else 0
        return subprocess.CompletedProcess(argv, code, "" if code else "agentihooks-hive.service\n", "away")

    bao = openbao_kv.OpenBao("https://bao.example", "t", opener=Bao())
    lines = remove.remove(store, bao, plan, _host(Clock(store, plan.hive, 0), answer, tmp_path))

    pods = ["ssh://worker@hive-jr63-0:22", "ssh://worker@hive-jr63-1:22"]
    assert _reached(run) == pods
    host = [line for line in lines if line.startswith("host: ")]
    assert len(host) == 2
    for line, target in zip(host, pods, strict=True):
        said = f"could not stop the services on {target}" if target == down else "stopped and disabled"
        assert said in line and target in line


@pytest.mark.feature("hive-two-pods-remove-and-rename")
@pytest.mark.parametrize("field", ["name", "made_as"])
def test_a_removal_never_reaches_a_hive_that_carries_a_pod_like_name(store: Any, tmp_path: Path, field: str) -> None:
    plan, run = _pods(store, ("hive-jr63", "hive-jr63-1"))
    other = _member(store, "hive-jr63-1")
    if field == "made_as":
        auth.rename(store.redis, other, "hive-ab23", "hive-jr63-1")

    bao = openbao_kv.OpenBao("https://bao.example", "t", opener=Bao())
    remove.remove(store, bao, plan, _host(Clock(store, plan.hive, 0), run, tmp_path))

    assert _reached(run) == ["ssh://worker@hive-jr63:22"]


@pytest.mark.feature("hive-two-pods-remove-and-rename")
def test_a_dry_run_names_both_terminals_and_reaches_neither(store: Any, tmp_path: Path) -> None:
    plan, run = _pods(store, ("hive-jr63-0", "hive-jr63-1"))

    lines = remove.remove(store, None, replace(plan, dry_run=True), _host(Clock(store, plan.hive, 0), run, tmp_path))

    units = "agentihooks-hive.service and agentihooks-scheduler.service"
    assert [line for line in lines if line.startswith("host: ")] == [
        f"host: would stop and disable {units} where installed on ssh://worker@hive-jr63-{pod}:22" for pod in (0, 1)
    ]
    assert _reached(run) == []


@pytest.mark.feature("hive-two-pods-remove-and-rename")
def test_a_hive_with_a_pod_like_name_is_stopped_by_that_name_after_its_records_are_gone(
    store: Any, tmp_path: Path
) -> None:
    _, run = _pods(store, ("hive-jr63", "hive-jr63-1"))
    plan = remove.Plan("gone", "hive-jr63-1", "k8s/x", wait_s=30)
    bao = openbao_kv.OpenBao("https://bao.example", "t", opener=Bao())

    remove.remove(store, bao, plan, _host(Clock(store, "gone", 0), run, tmp_path))

    assert _reached(run) == ["ssh://worker@hive-jr63-1:22"]


@pytest.mark.feature("hive-remove-stops-host-services")
@pytest.mark.parametrize(("code", "printed"), [(0, "agentihooks-hive.service\n"), (1, "")], ids=["stopped", "refused"])
def test_the_host_stop_disables_only_the_installed_units_and_fails_on_a_refused_stop(
    tmp_path: Path, code: int, printed: str
) -> None:
    units = tmp_path / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    (units / "agentihooks-hive.service").write_text("")
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "systemctl.log"
    systemctl = tools / "systemctl"
    systemctl.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexit {code}\n')
    systemctl.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": f"{tools}:/usr/bin:/bin"}

    ran = subprocess.run(["sh", "-c", STOP], env=env, capture_output=True, text=True, timeout=30, check=False)

    assert (ran.returncode, ran.stdout) == (code, printed)
    assert log.read_text() == "--user disable --now agentihooks-hive.service\n"


class Drill(Clock):
    def sleep(self, seconds: float) -> None:
        self.slept += 1
        self.now += seconds
        if self.slept == 1:
            for name, task in (("engineer@1", "t1"), ("engineer@7", "t7")):
                handed = next(agent for agent in self.store.agents(SLUG) if agent.name == name)
                self.store.envelopes[(SLUG, task)] = {"agent": name}
                self.store.put_agent(SLUG, replace(handed, state="ended"))
            crashed = next(agent for agent in self.store.agents(SLUG) if agent.name == "ci@2")
            self.store.put_agent(SLUG, replace(crashed, state="ended"))


def _claimed(store: Swarm, member: str, name: str, task: str, lane: str = "eng", state: str = "working") -> dict:
    store.put_agent(SLUG, AgentRecord(name, lane, task, seat=f"{lane}-{task}@{SLUG}", hive=member, state=state))
    store.redis.set(store.key(SLUG, "claim", task), name)
    store.redis.set(store.key(SLUG, "claim", task, "generation"), 7)
    return {"id": task, "state": "claimed", "claimed_by": name}


def test_remove_with_running_agents_leaves_every_unfinished_claim_handed_off_or_released_with_true_counts(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    elsewhere = AgentRecord("engineer@9", "eng", "t9", seat=f"eng-9@{SLUG}", hive="other", state="working")
    store.put_agent(SLUG, elsewhere)
    rows = [
        _claimed(store, member, "engineer@1", "t1"),
        _claimed(store, member, "ci@2", "t2", lane="ci"),
        {**_claimed(store, member, "engineer@3", "t3"), "state": "pr"},
        {**_claimed(store, member, "engineer@4", "t4", state="finished"), "state": "pr"},
        {**_claimed(store, member, "ci@6", "t6", lane="ci", state="ended"), "claimed_by": "engineer@8"},
        _claimed(store, member, "engineer@7", "t7"),
    ]
    store.redis.delete(store.key(SLUG, "claim", "t3"))
    store.put_agent(SLUG, AgentRecord("engineer@5", "eng", "", seat=f"eng-5@{SLUG}", hive=member, state="working"))
    ledger = Ledger(rows)
    plan = remove.Plan(member, "anton-9", "k8s/agentihooks-hive-anton-9", wait_s=30)
    bao = openbao_kv.OpenBao("https://bao.example", "t", opener=Bao())
    clock = Drill(store, member, 0)

    done = remove.remove(store, bao, plan, _host(clock, Run(), tmp_path, ledger))

    assert done[:5] == [
        f"drain: drained {member}: 5 agents ordered to hand off; 2 handed off: engineer@1, engineer@7; "
        "3 claims released: t2, t3, t6; 6 agents retired: ci@2, ci@6, engineer@1, engineer@3, engineer@5, engineer@7",
        "drain: engineer@3, engineer@5 still ran after 30 seconds and were retired",
        "host: herdr holds no machine anton-9, so there is no SSH route to stop its services on",
        f"member: revoked member {member}",
        f"signer: {remove.NO_SIGNER}",
    ]
    assert (clock.now, clock.slept) == (30, 2)
    assert sorted(ledger.updates) == [
        ("t2", {"state": "open", "claimed_by": ""}, ("claimed", "pr")),
        ("t3", {"state": "open", "claimed_by": ""}, ("claimed", "pr")),
    ]
    claims = [store.claimant(SLUG, task) for task in ("t1", "t2", "t3", "t4", "t6", "t7")]
    assert claims == ["engineer@1", None, None, "engineer@4", None, "engineer@7"]
    refunded = {"t2": "ci@2:7", "t3": "engineer@3:7", "t6": "ci@6:7"}
    assert store.redis.hgetall(store.key(SLUG, "refunded")) == refunded
    assert sorted(agent.name for agent in store.agents(SLUG)) == ["engineer@4", "engineer@9"]
    assert not auth.member(store.redis, member)


def test_a_retirement_the_store_refuses_stops_remove_before_the_hive_is_deleted(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = _member(store)
    store.put_agent(SLUG, AgentRecord("ci@2", "ci", "t2", seat=f"ci-2@{SLUG}", hive=member, state="ended"))
    monkeypatch.setattr(store, "drop_agent", lambda slug, name: False)
    plan = remove.Plan(member, "anton-9", "k8s/agentihooks-hive-anton-9", wait_s=30)
    bao = openbao_kv.OpenBao("https://bao.example", "t", opener=Bao())

    with pytest.raises(auth.HiveError) as refused:
        remove.remove(store, bao, plan, _host(Clock(store, member, 99), Run(), tmp_path, Ledger()))

    assert str(refused.value) == f"ci@2 on hive {member} kept its record; run remove again"
    assert auth.member(store.redis, member)


def test_an_ended_agent_whose_task_already_moved_on_is_retired_without_touching_the_task(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    store.put_agent(SLUG, AgentRecord("ci@2", "ci", "t2", seat=f"ci-2@{SLUG}", hive=member, state="ended"))
    ledger = Ledger([{"id": "t2", "state": "claimed", "claimed_by": "ci@5"}])
    plan = remove.Plan(member, "anton-9", "p", wait_s=30)

    assert remove.drain(store, plan, _host(Clock(store, member, 99), Run(), tmp_path, ledger)) == [
        f"drained {member}: 0 agents ordered to hand off; 0 handed off: none; 0 claims released: none; 1 agents retired: ci@2"
    ]
    assert ledger.updates == []
    assert store.agents(SLUG) == []


def test_the_hive_is_named_by_its_member_or_its_name_and_a_gone_name_stands_for_both(store):
    member = _member(store, "anton-7")
    assert remove.resolve(store.redis, member) == (member, "anton-7")
    assert remove.resolve(store.redis, "anton-7") == (member, "anton-7")
    auth.revoke(store.redis, member)
    with pytest.raises(auth.HiveError, match="pass --label"):
        remove.resolve(store.redis, member)
    remove.forget(store.redis, member)
    with pytest.raises(auth.HiveError, match="pass --label"):
        remove.resolve(store.redis, member)
    registry.update(store.redis, "anton-8", ["ui=no"])
    with pytest.raises(auth.HiveError, match="pass --label"):
        remove.resolve(store.redis, "anton-8")
    assert remove.resolve(store.redis, "swarm-hive-004") == ("swarm-hive-004", "swarm-hive-004")


@pytest.mark.feature("hive-member-openbao-token")
def test_the_member_step_of_hive_remove_ends_the_member_openbao_token(store: Any) -> None:
    from tests.codex_fakes import BAO_TOKEN, BAO_URL
    from tests.hive.test_invite import TokenBao

    fake = TokenBao()
    fake.tokens = {"accessor-gone": "token-gone", "accessor-kept": "token-kept"}
    member = auth.mint(store.redis, "anton-9", "accessor-gone")["id"]
    kept = auth.mint(store.redis, "anton-8", "accessor-kept")["id"]
    step = dict(remove.STEPS)["member"]

    done = step(store, openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, fake), remove.Plan(member, "anton-9", "p"), remove.Host())

    assert done == [f"revoked member {member}"]
    assert fake.revoked == ["accessor-gone"]
    assert fake.tokens == {"accessor-kept": "token-kept"}
    assert sorted(auth.members(store.redis)) == [kept]


@pytest.mark.parametrize("state", ["starting", "retiring", "launching", "suspect"])
def test_an_agent_in_any_state_but_finished_holds_the_drain_until_its_wait_ends(
    store: Any, tmp_path: Path, state: str
) -> None:
    member = _member(store)
    row = _claimed(store, member, "engineer@1", "t1", state=state)
    ledger = Ledger([row])
    plan = remove.Plan(member, "anton-9", "k8s/agentihooks-hive-anton-9", wait_s=15)
    clock = Clock(store, member, 99)

    done = remove.drain(store, plan, _host(clock, Run(), tmp_path, ledger))

    assert done[1] == "engineer@1 still ran after 15 seconds and were retired"
    assert clock.slept == 1
    assert ledger.rows["t1"]["state"] == "open"
    assert store.agents(SLUG) == []


def test_an_ended_agent_on_the_hive_does_not_hold_the_drain(store):
    member = _member(store)
    _agent(store, member)
    store.put_agent(SLUG, replace(store.agents(SLUG)[0], state="ended"))
    assert remove.hosted(store, member) == []


def _orders(store, seat):
    return [item for inbox in InboxStore(store.redis).worlds() for item in inbox.inbox(seat)]


def test_a_stopping_hive_orders_its_agents_to_hand_off_once_and_ends_when_they_are_gone(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    _agent(store, member)
    clock = Clock(store, member, 2)

    settled = remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 1 ordered to hand off"
    assert (clock.now, clock.slept) == (2 * remove.POLL_S, 2)
    assert registry.show(store.redis, member)["draining"] == "yes"
    orders = _orders(store, "engineer@1")
    assert [(item.sender, item.text) for item in orders] == [
        (remove.SENDER, remove.ROLL.format(hive=member, slug=SLUG))
    ]
    assert f"agentihooks swarm {SLUG} handoff" in orders[0].text
    assert "another hive" in orders[0].text
    assert "even while you wait on checks, a merge or a reply" in orders[0].text


def test_a_stopping_hive_with_no_agents_orders_nothing(store: Any, tmp_path: Path) -> None:
    member = _member(store)
    clock = Clock(store, member, 99)

    settled = remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 0 ordered to hand off"
    assert clock.slept == 0
    assert _orders(store, "engineer@1") == []


def _pausing(call: Callable[..., Any], clock: Clock, begin: float, end: float) -> Callable[..., Any]:
    """``call``, unanswered by the store from ``begin`` until just before ``end`` on the clock of the drain."""

    def asked(*args: Any, **kwargs: Any) -> Any:
        if begin <= clock.now < end:
            raise StoreSilent("no answer")
        return call(*args, **kwargs)

    return asked


@pytest.mark.feature("hive-roll-loses-no-work")
def test_a_stopping_hive_waits_on_for_its_agents_when_the_store_misses_answers(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = _member(store)
    _agent(store, member)
    clock = Clock(store, member, 5)
    looked = _pausing(store.handoff_envelope, clock, remove.POLL_S, 3 * remove.POLL_S)
    monkeypatch.setattr(store, "handoff_envelope", looked)

    settled = remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 1 ordered to hand off"
    assert clock.slept == 5
    assert len(_orders(store, "engineer@1")) == 1


@pytest.mark.feature("hive-roll-loses-no-work")
def test_a_stopping_hive_starts_its_drain_once_the_store_answers(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = _member(store)
    _agent(store, member)
    clock = Clock(store, member, 3)
    monkeypatch.setattr(registry, "update", _pausing(registry.update, clock, 0, remove.POLL_S))

    settled = remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 1 ordered to hand off"
    record = registry.show(store.redis, member)
    assert record is not None
    assert (record["draining"], len(record["drains"])) == ("yes", 1)


@pytest.mark.feature("hive-roll-loses-no-work")
def test_a_recovery_handoff_the_store_misses_is_written_once_it_answers(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.handoff import envelope

    member = _member(store)
    _agent(store, member)
    clock = Clock(store, member, 99)
    monkeypatch.setattr(envelope, "build", lambda swarm, slug, agent, reason, rows, at, run: {"agent": agent.name})
    monkeypatch.setattr(store, "put_handoff", _pausing(store.put_handoff, clock, 30, 45))

    settled = remove.settle(store, member, 30, _host(clock, Run(), tmp_path))

    assert settled.startswith(f"hive {member} stops after 30 seconds; engineer@1 did not hand off")
    assert store.envelopes[(SLUG, "t1")] == {"agent": "engineer@1"}


@pytest.mark.feature("hive-roll-loses-no-work")
def test_a_store_silent_past_the_whole_wait_ends_the_drain_with_its_error(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = _member(store)
    _agent(store, member)
    clock = Clock(store, member, 99)
    monkeypatch.setattr(store, "handoff_envelope", _pausing(store.handoff_envelope, clock, 0, 10_000))

    with pytest.raises(StoreSilent):
        remove.settle(store, member, 600, _host(clock, Run(), tmp_path))

    assert clock.now == 600


@pytest.mark.feature("master-drain-order")
def test_a_stopping_hive_counts_the_drain_order_its_agent_already_holds_and_sends_no_second_one(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    _agent(store, member)
    text = handoff_order.LEAVE.format(hive=member, slug=SLUG)
    held = InboxStore(store.redis).send(remove.SENDER, "engineer@1", text)

    settled = remove.settle(store, member, 3600, _host(Clock(store, member, 1), Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 1 ordered to hand off"
    assert [(item.id, item.state) for item in _orders(store, "engineer@1")] == [(held.id, "cancelled")]


@pytest.mark.feature("master-drain-order")
@pytest.mark.parametrize(
    ("sender", "text"),
    [(remove.SENDER, handoff_order.ORDER), ("ci@7", handoff_order.LEAVE)],
    ids=["another-text", "another-sender"],
)
def test_a_stopping_hive_still_orders_an_agent_whose_open_message_is_no_drain_order(
    store: Any, tmp_path: Path, sender: str, text: str
) -> None:
    member = _member(store)
    _agent(store, member)
    other = InboxStore(store.redis).send(sender, "engineer@1", text.format(hive=member, slug=SLUG))

    settled = remove.settle(store, member, 3600, _host(Clock(store, member, 1), Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 1 ordered to hand off"
    found = {item.id: item for item in _orders(store, "engineer@1")}
    assert found.pop(other.id).state == "pending"
    assert [(item.text, item.state) for item in found.values()] == [
        (remove.ROLL.format(hive=member, slug=SLUG), "cancelled")
    ]


def _remote(store: Any, member: str, name: str, seat: str, report: dict | None, launched_at: int = 0) -> None:
    store.put_agent(
        SLUG,
        AgentRecord(
            name,
            "ci",
            f"task-{name}",
            seat=seat,
            hive=member,
            state="working",
            execution_id=f"exec-{name}",
            generation=3,
            launched_at=launched_at,
        ),
    )
    if report is not None:
        row = {"agent": name, "slug": SLUG, "execution_id": f"exec-{name}", "generation": 3, **report}
        store.redis.hset(join_report.key(member), f"exec-{name}", json.dumps(row))


@pytest.mark.feature("hive-release-drain-live-agents")
def test_a_release_roll_orders_no_seat_whose_agent_ended_or_never_reported_past_a_heartbeat(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    _remote(store, member, "ci@2", f"ci-2@{SLUG}", {"status": "ended", "heartbeat_at": 1, "ended_at": 2})
    _remote(store, member, "ci@3", f"ci-3@{SLUG}", None, launched_at=1_793_500 - join_report.HEARTBEAT_MS)
    clock = Clock(store, member, 99)

    settled = remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 0 ordered to hand off"
    assert clock.slept == 0
    assert _orders(store, "ci@2") == []
    assert _orders(store, "ci@3") == []


@pytest.mark.feature("hive-release-drain-live-agents")
def test_a_release_roll_still_orders_a_reporting_agent_and_one_launched_under_a_heartbeat_ago_or_at_no_time(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    _remote(store, member, "ci@2", f"ci-2@{SLUG}", {"status": "running", "heartbeat_at": 1})
    _remote(store, member, "ci@3", f"ci-3@{SLUG}", None, launched_at=1_793_500 - join_report.HEARTBEAT_MS + 1)
    _remote(store, member, "ci@4", f"ci-4@{SLUG}", None)

    settled = remove.settle(store, member, 3600, _host(Clock(store, member, 1), Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 3 ordered to hand off"
    for name in ("ci@2", "ci@3", "ci@4"):
        assert [item.text for item in _orders(store, name)] == [remove.ROLL.format(hive=member, slug=SLUG)]


class Successor:
    def __init__(self, store):
        self.store, self.now, self.slept = store, 0.0, 0

    def sleep(self, seconds: float) -> None:
        self.slept += 1
        self.now += seconds
        for agent in self.store.agents(SLUG):
            if _orders(self.store, agent.name):
                self.store.put_agent(SLUG, replace(agent, state="finished"))

    def __call__(self):
        return self.now


def test_a_release_roll_ends_its_drain_one_poll_after_its_agents_obey_the_order_not_at_the_grace(store, tmp_path):
    member = _member(store)
    _agent(store, member)
    store.put_agent(SLUG, AgentRecord("ci@1", "ci", "t2", seat=f"ci-1@{SLUG}", hive=member, state="working"))
    clock = Successor(store)

    settled = remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 2 ordered to hand off"
    assert (clock.now, clock.slept) == (remove.POLL_S, 1)
    assert remove.hosted(store, member) == []


class Answering(Successor):
    def sleep(self, seconds: float) -> None:
        for item in _orders(self.store, "engineer@1"):
            InboxStore(self.store.redis).close(item.id, "engineer@1", "done", "handed off")
        super().sleep(seconds)


def _withdrawn(member):
    return f"cancelled: {remove.WITHDRAWN.format(hive=member)}"


def _removed(member: str) -> str:
    return f"cancelled: hive {member} was removed, so its hand off order no longer applies"


def test_a_release_roll_withdraws_every_unanswered_order_when_its_drain_ends_so_a_later_occupant_reads_none(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    _agent(store, member)
    store.put_agent(SLUG, AgentRecord("ci@1", "ci", "t2", seat=f"ci-1@{SLUG}", hive=member, state="working"))

    remove.settle(store, member, 3600, _host(Successor(store), Run(), tmp_path))

    for name, seat, successor in (("engineer@1", SEAT, "engineer@2"), ("ci@1", f"ci-1@{SLUG}", "ci@2")):
        assert [(item.state, item.reason) for item in _orders(store, name)] == [("cancelled", _withdrawn(member))]
        SeatRegistry(store.redis).occupy(seat, successor, 1)
        assert InboxStore(store.redis).open_mail(successor) == []


class Relieved(Successor):
    def __init__(self, store: Any, seat: str, successor: str) -> None:
        super().__init__(store)
        self.seat, self.successor = seat, successor
        self.held: list[str] = []
        self.read: list[str] = []

    def sleep(self, seconds: float) -> None:
        inbox = InboxStore(self.store.redis)
        for agent in self.store.agents(SLUG):
            if agent.seat == self.seat and agent.name != self.successor:
                self.held = [item.text for item in inbox.open_mail(agent.name)]
                exits.settle(inbox, agent.name, self.seat, "handed off")
                self.store.put_agent(SLUG, replace(agent, state="finished"))
        SeatRegistry(self.store.redis).occupy(self.seat, self.successor, 2)
        successor = AgentRecord(self.successor, "ci", "t4", seat=self.seat, hive="hive-one", state="working")
        self.store.put_agent(SLUG, successor)
        self.read = [item.text for item in inbox.open_mail(self.successor)]
        self.slept += 1
        self.now += seconds


@pytest.mark.feature("hive-drain-order-one-life")
def test_a_release_roll_order_reaches_only_the_agent_on_the_draining_hive_and_closes_when_it_leaves_its_seat(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    seat = f"ci-4@{SLUG}"
    store.put_agent(SLUG, AgentRecord("ci@4", "ci", "t4", seat=seat, hive=member, state="working"))
    SeatRegistry(store.redis).occupy(seat, "ci@4", 1)
    clock = Relieved(store, seat, "ci@5")

    remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert clock.read == []
    assert clock.held == [remove.ROLL.format(hive=member, slug=SLUG)]
    assert [(item.state, item.reason) for item in _orders(store, "ci@4")] == [
        ("done", "done: ci@4 handed off; its hive hand off order ended with it")
    ]
    assert _orders(store, seat) == []


def test_a_release_roll_keeps_the_outcome_of_an_order_its_agent_answered(store: Any, tmp_path: Path) -> None:
    member = _member(store)
    _agent(store, member)
    store.put_agent(SLUG, AgentRecord("ci@1", "ci", "t2", seat=f"ci-1@{SLUG}", hive=member, state="working"))

    remove.settle(store, member, 3600, _host(Answering(store), Run(), tmp_path))

    assert [(item.state, item.reason) for item in _orders(store, "engineer@1")] == [("done", "done: handed off")]
    assert [(item.state, item.reason) for item in _orders(store, "ci@1")] == [("cancelled", _withdrawn(member))]


def test_a_release_roll_that_writes_recovery_handoffs_withdraws_its_orders_too(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.handoff import envelope

    member = _member(store)
    _agent(store, member)
    monkeypatch.setattr(envelope, "build", lambda swarm, slug, agent, reason, rows, at, run: {"agent": agent.name})

    settled = remove.settle(store, member, 30, _host(Clock(store, member, 99), Run(), tmp_path))

    assert settled.startswith(f"hive {member} stops after 30 seconds; engineer@1 did not hand off")
    assert [(item.state, item.reason) for item in _orders(store, "engineer@1")] == [("cancelled", _withdrawn(member))]


@pytest.mark.feature("hive-remove-drain-withdraws-orders")
def test_a_hive_remove_drain_withdraws_every_unanswered_order_when_it_ends_so_a_later_occupant_reads_none(
    store: Any, tmp_path: Path
) -> None:
    member = _member(store)
    _agent(store, member)
    store.put_agent(SLUG, AgentRecord("ci@1", "ci", "t2", seat=f"ci-1@{SLUG}", hive=member, state="working"))
    plan = remove.Plan(member, "anton-9", "p", wait_s=600)

    remove.drain(store, plan, _host(Successor(store), Run(), tmp_path))

    for name, seat, successor in (("engineer@1", SEAT, "engineer@2"), ("ci@1", f"ci-1@{SLUG}", "ci@2")):
        assert [(item.state, item.reason) for item in _orders(store, name)] == [("cancelled", _removed(member))]
        SeatRegistry(store.redis).occupy(seat, successor, 1)
        assert InboxStore(store.redis).open_mail(successor) == []


@pytest.mark.feature("hive-remove-drain-withdraws-orders")
def test_a_hive_remove_drain_keeps_the_outcome_of_an_order_its_agent_answered(store: Any, tmp_path: Path) -> None:
    member = _member(store)
    _agent(store, member)
    store.put_agent(SLUG, AgentRecord("ci@1", "ci", "t2", seat=f"ci-1@{SLUG}", hive=member, state="working"))
    plan = remove.Plan(member, "anton-9", "p", wait_s=600)

    remove.drain(store, plan, _host(Answering(store), Run(), tmp_path))

    assert [(item.state, item.reason) for item in _orders(store, "engineer@1")] == [("done", "done: handed off")]
    assert [(item.state, item.reason) for item in _orders(store, "ci@1")] == [("cancelled", _removed(member))]


def test_a_stopping_hive_writes_a_recovery_handoff_for_each_agent_still_running_at_the_deadline(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.handoff import envelope

    member = _member(store)
    _agent(store, member)
    store.put_agent(SLUG, AgentRecord("engineer@2", "eng", "t2", seat=f"eng-2@{SLUG}", hive=member))
    clock, run, built = Clock(store, member, 99), Run(), []

    def build(swarm, slug, agent, reason, rows, at, run):
        built.append((swarm, slug, agent.name, reason, rows, at, run))
        return {"agent": agent.name, "reason": reason}

    monkeypatch.setattr(envelope, "build", build)

    settled = remove.settle(store, member, 30, _host(clock, run, tmp_path))

    assert settled == (
        f"hive {member} stops after 30 seconds; engineer@1, engineer@2 did not hand off, "
        "so each got a recovery handoff and its task reopens once the swarm retires it"
    )
    assert (clock.now, clock.slept) == (30, 2)
    assert [len(_orders(store, name)) for name in ("engineer@1", "engineer@2")] == [1, 1]
    for name, task, seat in (("engineer@1", "t1", SEAT), ("engineer@2", "t2", f"eng-2@{SLUG}")):
        text = remove.RECOVERY.format(name=name, task=task, hive=member, wait=30, folder=folder(SLUG, task), pushed="")
        assert store.handoffs[(SLUG, task)] == (text, seat)
        assert text.endswith(
            f"## Next\nRead the task folder {folder(SLUG, task)} (steering.md, progress.md, proof.md) and the ledger "
            f"task {task}, then continue the task.\n\n## Read first\n{folder(SLUG, task)}/progress.md\n\n"
            "<!-- handoff complete -->\n"
        )
        assert text.startswith(f"## Intent\nContinue task {task}; hive {member} stopped for a release while {name}")
        assert "within 30 seconds of its handoff order" in text
        assert store.envelopes[(SLUG, task)] == {"agent": name, "reason": "exit"}
        transfer = next(row for row in transfers.list_transfers(store, SLUG) if row["task"] == task)
        assert (transfer["predecessor"], transfer["seat"], transfer["reason"]) == (name, seat, "exit")
        assert transfer["handoff"] == text
        assert transfer["next"] == first_next(text)
        assert transfer["at"] == 1793500
    assert built == [
        (store, SLUG, "engineer@1", "exit", None, 1793500, run),
        (store, SLUG, "engineer@2", "exit", None, 1793500, run),
    ]


@pytest.mark.parametrize("handed", [False, True])
@pytest.mark.parametrize("identified", [False, True])
@pytest.mark.feature("hive-drain-settle-releases-ghosts")
def test_a_member_settle_releases_its_claim_after_handoff_and_keeps_its_sibling(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handed: bool, identified: bool
) -> None:
    from scripts.handoff import envelope

    hive = _member(store)
    at = 1_793_500
    monkeypatch.setattr(registry, "wall_ms", lambda: at)
    monkeypatch.setattr(envelope, "build", lambda swarm, slug, agent, reason, rows, at, run: {"agent": agent.name})
    registry.join(store.redis, hive, "old", at - 5_000)
    registry.join(store.redis, hive, "new", at - 1_000)
    own = _claimed(store, hive, "engineer@1", "t1")
    sibling = _claimed(store, hive, "engineer@2", "t2")
    for agent in store.agents(SLUG):
        store.put_agent(
            SLUG,
            replace(
                agent,
                member=("old" if agent.task == "t1" else "new") if identified else "",
                runtime_target={"process_namespace": "boot/old" if agent.task == "t1" else "boot/new"}
                if identified
                else {},
            ),
        )
    if handed:
        store.put_handoff(SLUG, "t1", "agent handoff", seat=SEAT, envelope={"agent": "engineer@1"})
    ledger = Ledger([own, sibling])
    clock = Clock(store, hive, 99)
    host = replace(_host(clock, Run(), tmp_path, ledger), namespace=lambda: "boot/old", started=lambda: 0)
    store.redis.set(remove.reports.key(hive), json.dumps({"started_at": at - 1_000, "names": ["engineer@2"]}))

    remove.settle(store, hive, 0, host, "old")

    assert [agent.name for agent in store.agents(SLUG)] == ["engineer@2"]
    assert store.claimant(SLUG, "t1") is None
    assert ledger.rows["t1"]["state"] == "open"
    assert ledger.rows["t1"]["claimed_by"] == ""
    assert store.handoff_envelope(SLUG, "t1")["agent"] == "engineer@1"
    assert store.handoff(SLUG, "t1")
    assert store.claimant(SLUG, "t2") == "engineer@2"
    assert ledger.rows["t2"]["state"] == "claimed"
    record = registry.show(store.redis, hive)
    assert record is not None and record.get("draining") != "yes"


@pytest.mark.feature("hive-drain-settle-releases-ghosts")
def test_a_settle_whose_retirement_is_refused_names_the_hive_and_keeps_the_handoff(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hive = _member(store)
    row = _claimed(store, hive, "engineer@1", "t1")
    store.put_handoff(SLUG, "t1", "agent handoff", seat=SEAT, envelope={"agent": "engineer@1"})
    monkeypatch.setattr(store, "drop_agent", lambda slug, name: False)
    ledger = Ledger([row])
    host = _host(Clock(store, hive, 99), Run(), tmp_path, ledger)

    with pytest.raises(auth.HiveError) as refused:
        remove.settle(store, hive, 0, host)

    assert str(refused.value) == f"engineer@1 on hive {hive} kept its record; run remove again"
    assert [agent.name for agent in store.agents(SLUG)] == ["engineer@1"]
    assert store.handoff(SLUG, "t1") == "agent handoff"
    assert store.handoff_envelope(SLUG, "t1") == {"agent": "engineer@1"}
    assert store.claimant(SLUG, "t1") is None
    assert ledger.rows["t1"]["state"] == "open"


@pytest.mark.feature("hive-roll-loses-no-work")
@pytest.mark.parametrize(("wait_s", "recovery_at"), [(30, 30), (180, 180), (300, 180), (375, 195), (1200, 1020)])
def test_a_release_roll_starts_recovery_180_seconds_before_its_wait_ends_and_never_cuts_a_short_wait(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wait_s: int, recovery_at: int
) -> None:
    member = _member(store)
    _agent(store, member)
    clock = Clock(store, member, 99)
    monkeypatch.setattr(remove, "_recover", lambda store, hive, wait, remaining, host: f"recovered after {wait}")

    assert remove.settle(store, member, wait_s, _host(clock, Run(), tmp_path)) == f"recovered after {recovery_at}"

    assert clock.now == recovery_at
    record = registry.show(store.redis, member)
    assert record is not None
    [entry] = record["drains"]
    assert entry["deadline_at"] == 1_793_500 + wait_s * 1000


@pytest.mark.feature("master-handoff-carries-orders")
def test_a_master_still_running_at_the_deadline_gets_a_recovery_envelope_naming_its_orders_unknown(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.handoff import envelope

    member = _member(store)
    _agent(store, member)
    store.put_agent(SLUG, AgentRecord("master@1", "master", "master", seat=f"master@{SLUG}", hive=member))
    monkeypatch.setattr(envelope, "build", lambda swarm, slug, agent, reason, rows, at, run: {"agent": agent.name})

    remove.settle(store, member, 30, _host(Clock(store, member, 99), Run(), tmp_path))

    assert store.envelopes[(SLUG, "t1")] == {"agent": "engineer@1"}
    assert store.envelopes[(SLUG, "master")] == {"agent": "master@1", "orders": "unknown"}


@pytest.mark.feature("hive-drain-push-resume")
def test_a_release_roll_orders_each_agent_to_commit_and_push_before_it_hands_off(store: Any, tmp_path: Path) -> None:
    member = _member(store)
    _agent(store, member)

    remove.settle(store, member, 3600, _host(Clock(store, member, 1), Run(), tmp_path))

    (order,) = _orders(store, "engineer@1")
    assert "commit and push your branch so no work is lost with the pod" in order.text
    assert order.text.index("commit and push") < order.text.index("hand off with the handoff skill")


@pytest.mark.feature("hive-drain-push-resume")
def test_an_agent_still_running_at_the_deadline_has_its_unpushed_worktrees_pushed_and_named_in_its_recovery(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from hooks.lifecycle import gitstate
    from scripts.handoff import envelope

    member = _member(store)
    _agent(store, member)
    monkeypatch.setattr(envelope, "build", lambda swarm, slug, agent, reason, rows, at, run: {"agent": agent.name})
    states: dict[str, tuple[tuple[str, ...], bool] | None] = {
        "engineer-1": (("a.py",), False),
        "engineer-1-2": ((), True),
        "engineer-1-3": ((), False),
        "engineer-1-4": None,
        "engineer-10": (("b.py",), True),
    }
    for name in states:
        (tmp_path / "worktrees" / "agentihooks" / name).mkdir(parents=True)
    inspected: list[tuple[str, float]] = []

    def inspect(path: Path, now: float) -> SimpleNamespace | None:
        inspected.append((path.name, now))
        state = states[path.name]
        return None if state is None else SimpleNamespace(dirty=state[0], unpushed=state[1])

    monkeypatch.setattr(gitstate, "inspect", inspect)
    pushed: list[str] = []

    def rescue(path: Path) -> str:
        pushed.append(path.name)
        if path.name == "engineer-1-2":
            raise subprocess.TimeoutExpired(["git", "push"], 600)
        return f"wip/agentihooks/{path.name}"

    host = replace(_host(Clock(store, member, 99), Run(), tmp_path), rescue=rescue)
    store.put_agent(SLUG, AgentRecord("engineer@2", "eng", "t2", seat=f"eng-2@{SLUG}", hive=member))
    (tmp_path / "worktrees" / "agentihooks" / "engineer-2").mkdir(parents=True)
    states["engineer-2"] = ((), True)

    remove.settle(store, member, 30, host)

    assert pushed == ["engineer-1", "engineer-1-2", "engineer-2"]
    assert inspected == [
        *((name, 1793.5) for name in ("engineer-1", "engineer-1-2", "engineer-1-3", "engineer-1-4")),
        ("engineer-2", 1793.5),
    ]
    left = tmp_path / "worktrees" / "agentihooks" / "engineer-1-2"
    refs = (
        "pushed to wip/agentihooks/engineer-1, "
        f"left in worktree {left} because its push failed (Command '['git', 'push']' timed out after 600 seconds)"
    )
    text = remove.RECOVERY.format(
        name="engineer@1",
        task="t1",
        hive=member,
        wait=30,
        folder=folder(SLUG, "t1"),
        pushed=f"\nIts unpushed work: {refs}; continue from there.",
    )
    assert store.handoffs[(SLUG, "t1")] == (text, SEAT)
    assert f"still running.\nIts unpushed work: {refs}; continue from there.\n\n##" in text
    second = store.handoffs[(SLUG, "t2")][0]
    assert "\nIts unpushed work: pushed to wip/agentihooks/engineer-2; continue from there.\n" in second


def test_the_drain_pushes_through_the_lifecycle_wip_snapshot_from_the_worktree_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.lifecycle import act

    monkeypatch.setattr(act, "snapshot", lambda path: f"wip/{path.name}")

    assert remove.wip_push(tmp_path / "tree") == "wip/tree"
    assert remove.Host().rescue is remove.wip_push
    assert remove.Host().worktrees == Path.home() / "dev" / "worktrees"


@pytest.mark.parametrize("failure", ["action", "os"])
def test_a_failed_wip_push_names_the_worktree_left_behind(tmp_path: Path, failure: str) -> None:
    from hooks.lifecycle.act import ActionError

    error = ActionError("git push: rejected") if failure == "action" else OSError("disk gone")

    def rescue(path: Path) -> str:
        raise error

    host = remove.Host(rescue=rescue)

    assert remove._rescued(tmp_path / "tree", host) == (
        f"left in worktree {tmp_path / 'tree'} because its push failed ({error})"
    )


def test_an_agent_with_a_recorded_handoff_no_longer_holds_the_drain_and_keeps_its_document(store, tmp_path):
    member = _member(store)
    _agent(store, member)
    store.put_handoff(SLUG, "t1", "his own document", seat=SEAT, envelope={"agent": "engineer@1"})
    clock = Clock(store, member, 99)

    settled = remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 0 ordered to hand off"
    assert clock.slept == 0
    assert store.handoffs[(SLUG, "t1")] == ("his own document", SEAT)
    assert transfers.list_transfers(store, SLUG) == []


def test_a_handoff_an_earlier_occupant_left_on_the_task_still_holds_the_drain(store, tmp_path, monkeypatch):
    from scripts.handoff import envelope

    member = _member(store)
    _agent(store, member)
    store.put_handoff(SLUG, "t1", "an earlier document", seat=SEAT, envelope={"agent": "engineer@0"})
    monkeypatch.setattr(envelope, "build", lambda swarm, slug, agent, reason, rows, at, run: {"agent": agent.name})
    clock = Clock(store, member, 99)

    settled = remove.settle(store, member, 30, _host(clock, Run(), tmp_path))

    assert settled.startswith(f"hive {member} stops after 30 seconds; engineer@1 did not hand off")
    assert clock.slept == 2
    assert store.envelopes[(SLUG, "t1")] == {"agent": "engineer@1"}
    text = remove.RECOVERY.format(
        name="engineer@1", task="t1", hive=member, wait=30, folder=folder(SLUG, "t1"), pushed=""
    )
    assert store.handoffs[(SLUG, "t1")] == (text, SEAT)


def test_an_agent_with_no_task_holds_no_drain_and_gets_no_recovery_handoff(store, tmp_path):
    member = _member(store)
    store.put_agent(SLUG, AgentRecord("engineer@3", "eng", "", seat=f"eng-3@{SLUG}", hive=member, state="working"))

    clock = Clock(store, member, 99)

    settled = remove.settle(store, member, 3600, _host(clock, Run(), tmp_path))

    assert settled == f"hive {member} drained: every agent handed off, 0 ordered to hand off"
    assert clock.slept == 0
    assert store.handoffs == {}
    assert transfers.list_transfers(store, SLUG) == []


def test_a_stopping_hive_with_no_record_is_refused_and_never_recorded(store, tmp_path):
    with pytest.raises(auth.HiveError) as refused:
        remove.settle(store, "pod-name", 30, _host(Clock(store, "pod-name", 1), Run(), tmp_path))

    assert str(refused.value) == "hive pod-name has no record to drain"
    assert registry.show(store.redis, "pod-name") is None


def test_the_drain_command_settles_this_hive_with_its_wait(store, monkeypatch, capsys):
    monkeypatch.setattr(cli, "redis_client", lambda: store.redis)
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "anton-9")
    seen = []

    monkeypatch.setattr(registry, "member_name", lambda: "anton-9-pod")

    def settled(swarm, hive, wait_s, host, member):
        seen.append((swarm.redis is store.redis, hive, wait_s, type(host), member))
        return "drained"

    monkeypatch.setattr(remove, "settle", settled)

    assert cli.main(["drain"]) == 0
    assert cli.main(["drain", "--wait", "5"]) == 0
    assert capsys.readouterr().out == "drained\ndrained\n"
    assert seen == [
        (True, "anton-9", 3600, remove.Host, "anton-9-pod"),
        (True, "anton-9", 5, remove.Host, "anton-9-pod"),
    ]


def test_the_drain_help_names_its_wait(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "300")
    with pytest.raises(SystemExit):
        cli.main(["drain", "--help"])
    shown = capsys.readouterr().out
    assert shown.startswith("usage: agentihooks hive drain [-h] [--wait WAIT]")
    assert " seconds to wait for its agents to finish\n" in shown
    assert " Take no new agents on this hive and wait until its agents finish\n" in cli._parser().format_help()


@pytest.mark.parametrize(
    ("target", "host"),
    [(TARGET, "[10.10.30.207]:2222"), ("ssh://worker@box:22", "box"), ("worker@box", "box")],
)
def test_the_known_host_entry_names_a_non_default_port(target, host):
    assert machine.known_host(target) == host


def test_an_openbao_failure_other_than_missing_is_raised():
    bao = openbao_kv.OpenBao("https://bao.example", "t", opener=Bao(503))
    with pytest.raises(openbao_kv.OpenBaoError):
        openbao_kv.delete(bao, "k8s/x")
    with pytest.raises(auth.HiveError) as refused:
        remove.unbank(bao, "k8s/x")
    assert str(refused.value) == "OpenBao HTTP 503: x"


def test_the_remove_command_refuses_without_openbao(monkeypatch, capsys):
    monkeypatch.delenv(openbao_kv.URL_ENV, raising=False)
    monkeypatch.delenv(openbao_kv.TOKEN_ENV, raising=False)
    assert cli.main(["remove", "abc"]) == 1
    assert "OPENBAO_URL" in capsys.readouterr().err


def test_the_remove_command_builds_its_plan_from_the_member_and_its_options(store, monkeypatch, capsys):
    member = _member(store)
    monkeypatch.setattr(cli, "redis_client", lambda: store.redis)
    monkeypatch.setenv(openbao_kv.URL_ENV, "https://bao.example")
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, "t")
    seen = []

    def removed(swarm, bao, plan, host):
        seen.append((swarm.redis is store.redis, bao, plan, type(host)))
        return []

    monkeypatch.setattr(remove, "remove", removed)

    assert cli.main(["remove", member]) == 0
    assert capsys.readouterr().out == "hive remove anton-9: every step ended\n"
    assert cli.main(["remove", "anton-9", "--dry-run"]) == 0
    given = ["--label", "l", "--path", "p", "--repo", "o/r", "--base", "main2", "--wait", "5"]
    assert cli.main(["remove", member, *given]) == 0
    assert cli.main(["remove", "anton-9", "--label", "l"]) == 0
    bao = openbao_kv.OpenBao("https://bao.example", "t")
    assert seen == [
        (True, bao, remove.Plan(member, "anton-9", "k8s/agentihooks-hive-anton-9"), remove.Host),
        (True, bao, remove.Plan(member, "anton-9", "k8s/agentihooks-hive-anton-9", dry_run=True), remove.Host),
        (True, bao, remove.Plan(member, "l", "p", "o/r", "main2", 5), remove.Host),
        (True, bao, remove.Plan(member, "l", "k8s/agentihooks-hive-l"), remove.Host),
    ]
    monkeypatch.delenv(openbao_kv.TOKEN_ENV)
    assert cli.main(["remove", member, "--dry-run"]) == 0
    assert seen[-1][1] is None


def test_the_remove_help_names_every_option(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "300")
    with pytest.raises(SystemExit):
        cli.main(["remove", "--help"])
    shown = capsys.readouterr().out
    assert shown.startswith(
        "usage: agentihooks hive remove [-h] [--label LABEL] [--path PATH] [--repo REPO] [--base BASE] [--wait WAIT] "
        "[--dry-run] NAME"
    )
    for text in (
        "hive name or member id",
        "herdr label and manifest name; defaults to the member's name",
        "OpenBao record under the secret mount; defaults to k8s/agentihooks-hive-LABEL",
        "repository holding the hive manifests; defaults to the-cloud-clockwork/antoncore",
        "branch the removal pull request merges into; defaults to dev",
        "seconds to wait for its agents to hand off",
        "Print every step, and write nothing",
    ):
        assert f" {text}\n" in shown
    assert " Drain a hive, then delete it from the store, herdr, known hosts, OpenBao and antoncore\n" in (
        cli._parser().format_help()
    )


def test_remove_of_hive_three_leaves_live_hive_two_untouched(store, tmp_path):
    two, three = _member(store, "swarm-hive-002"), _member(store, "swarm-hive-003")
    run = Run(
        [
            {"id": "p2", "label": "swarm-hive-002", "target": TARGET},
            {"id": "p3", "label": "swarm-hive-003", "target": "ssh://worker@10.10.30.207:2225"},
        ]
    )
    bao = openbao_kv.OpenBao("https://bao.example", "t", opener=Bao())
    hive, label = remove.resolve(store.redis, three)
    plan = remove.Plan(hive, label, "k8s/agentihooks-hive-swarm-hive-003", wait_s=600)

    remove.remove(store, bao, plan, _host(Clock(store, three, 0), run, tmp_path))

    assert label == "swarm-hive-003"
    assert [argv for argv, _ in run.calls if argv[:3] == ["herdr", "machine", "remove"]] == [
        ["herdr", "machine", "remove", "p3"]
    ]
    assert [argv[2] for argv, _ in run.calls if argv[0] == "ssh-keygen"] == ["[10.10.30.207]:2225"]
    assert auth.member(store.redis, two)
    assert two in store.redis.smembers(registry.INDEX)


def test_a_label_another_hive_member_holds_is_refused_as_the_default(store):
    live, duplicate = _member(store, "swarm-hive-002"), _member(store, "swarm-hive-002")

    with pytest.raises(auth.HiveError) as refused:
        remove.resolve(store.redis, duplicate)

    assert str(refused.value) == (
        f"hive {duplicate} is named swarm-hive-002, a name hive {live} also holds, so its herdr machine "
        "could be the other hive's; pass --label"
    )
    with pytest.raises(auth.HiveError, match="a name hive .* also holds"):
        remove.resolve(store.redis, "swarm-hive-002")
