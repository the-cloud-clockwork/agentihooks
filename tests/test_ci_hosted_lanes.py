import re
from collections.abc import Iterator
from functools import cache
from itertools import product
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests import mutation_run
from tests.test_ci_proof_branch_pushes import _runs_on

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[1]
_WORKFLOWS = _ROOT / ".github/workflows"

LANE = (
    "format('hosted-lane-{0}', "
    "((endsWith(github.run_id, '0') || endsWith(github.run_id, '1') || endsWith(github.run_id, '2')) && 'a') || "
    "((endsWith(github.run_id, '3') || endsWith(github.run_id, '4') || endsWith(github.run_id, '5')) && 'b') || 'c')"
)

DIRECT = {
    "ci-templates.yml": ("CI templates", "ci-templates"),
    "helm-kind.yml": ("Helm chart in kind", "helm-kind"),
    "ledger-load.yml": ("Ledger server load", "ledger-load"),
    "hierarchy-cpu.yml": ("Hierarchy CPU proof", "hierarchy-cpu"),
    "swarm-smoke.yml": ("Swarm container smoke", "swarm-smoke"),
    "swarm-node-smoke.yml": ("Swarm worker image smoke", "swarm-node-smoke"),
    "brain-smoke.yml": ("brain-smoke", "brain-smoke"),
    "writer-lock.yml": ("Writer lock", "writer-lock"),
    "tick-equivalence.yml": ("Tick equivalence", "tick-equivalence"),
    "events-smoke.yml": ("Events launch smoke", "events-smoke"),
    "feature-suite.yml": ("Feature suite", "feature-suite"),
    "worker-resources.yml": ("Worker resources", "worker-resources"),
    "startup-stages.yml": ("Startup stages", "startup-stages"),
}
LANE_USERS = {
    "chaos.yml",
    "queue-retry.yml:retry",
    "protected-execution-proof.yml",
    "test-leaks.yml",
    "swarm-node-image.yml",
    "swarm-dev-images.yml",
    "hive-worker.yml",
    "lost-runner.yml",
    "ci-lab-image.yml",
    "changelog.yml",
    "lab-check.yml:post",
    "lab-sandbox.yml",
    "pages.yml:build",
    "pages.yml:deploy",
    "vm-release.yml",
    "runner-reachability.yml",
    *DIRECT,
}
CALLED_LANES = {"executor-recipes-proof.yml"}
CALLED = {
    "semgrep.yml:feature-tests": "feature fixtures run in a called workflow and must not hold the caller lane",
    "semgrep.yml:charts": "a job added to a called workflow needs the called lane form for the branch lane grader",
    "semgrep.yml:gates": "the gates moved beside the scan run in a called workflow and must not hold the caller lane",
    "semgrep.yml:gates-again": "one more run of gates that only ran out of time must not hold the caller lane",
    "semgrep.yml:scan-again": "one more run of a scan that only ran out of time must not hold the caller lane",
    "dev-short.yml": "the short checks of a dev push run in its own run, one push at a time, and must not hold a lane",
    "release-equivalence.yml": "the ledger comparison runs inside the gate and must not hold the caller lane",
    "protected-execution-fixture.yml": "the protected execution fixture runs inside its proof caller's run and must not "
    "hold the caller lane",
}

EXCLUDED = {
    "branch-lanes.yml": "every branch push runs one short grader that must refuse and cancel lane skipping workflows at once",
    "codex-cache.yml": "main push, six hourly and manual, one short job that seeds the Codex and nats server caches, no pull request trigger",
    "promote.yml": "the release of a green gate waits only behind another release, never behind a branch's lane",
    "proofs.yml": "each proof dispatch runs in its own focused proof group and never waits behind a Tests dispatch",
    "publish-pypi.yml": "operator release path from main",
    "swarm-image.yml": "a manual dispatch runs no job; its jobs are gated to a dev push or a published release",
    "test.yml": "a branch dispatch waits in three lanes of its own, so no short job waits behind a full Tests run",
}
if (_WORKFLOWS / "access-audit.yml").exists():
    EXCLUDED["access-audit.yml"] = "dev push, weekly and manual, one short read only job, no pull request trigger"
SERIAL = {
    ("swarm-node-image.yml:hive", "hive-worker-release"): "every release's hive job queues behind the last one, so a "
    "newer published hive image always decides the release tag and no waiting hive job is replaced",
    (
        "gate-required.yml",
        "${{ format('gate-required-status-{0}', github.event.workflow_run.head_sha) }}",
    ): "status runs of one head post in order and none is replaced, while other heads and other workflows never "
    "wait on them",
    ("lab-check.yml", "lab-check-${{ github.event.client_payload.sha }}"): "every lab check dispatch of one head "
    "queues behind the last one, so the dispatch of one gate never replaces the pending dispatch of another",
}
CALLERS = ("test.yml", "proofs.yml")
REQUIRED = ("pull_request", "merge_group", "pull_request_target")
REFS = ("refs/heads/dev", "refs/heads/main", "refs/heads/diffcheck/plant", "refs/heads/task-branch")


if (_WORKFLOWS / "image-cleanup.yml").is_file():
    LANE_USERS = LANE_USERS | {"image-cleanup.yml"}
if (_WORKFLOWS / "actions-storage.yml").is_file():
    LANE_USERS = LANE_USERS | {"actions-storage.yml"}


class _Context(dict):
    def __getattr__(self, key):
        value = self.get(key, _Context())
        return _Context(value) if isinstance(value, dict) else value


def _evaluate(value, inputs=None, matrix=None, **github):
    if not isinstance(value, str) or not value.startswith("${{"):
        return value
    names = {
        "github": _Context(github),
        "inputs": _Context(inputs or {}),
        "matrix": _Context(matrix or {"part": 0, "shard": 0}),
        "endsWith": lambda text, end: str(text).endswith(end),
        "format": lambda template, *args: template.format(*args),
    }
    return eval(_compiled(value), {"__builtins__": {}}, names)


@cache
def _compiled(value):
    body = value.removeprefix("${{").removesuffix("}}").replace("&&", " and ").replace("||", " or ")
    return compile(body.strip(), "<expression>", "eval")


@cache
def _workflow(name: str) -> dict[Any, Any]:
    workflow = yaml.safe_load((_WORKFLOWS / name).read_text())
    if "on" in workflow:
        workflow[True] = workflow.pop("on")
    return workflow


@cache
def _all_blocks():
    found = []
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        workflow = _workflow(path.name)
        if "concurrency" in workflow:
            found.append((path.name, workflow["concurrency"]))
        for key, job in workflow.get("jobs", {}).items():
            if isinstance(job, dict) and "concurrency" in job:
                found.append((f"{path.name}:{key}", job["concurrency"]))
    return tuple(found)


def _blocks():
    return _all_blocks()


def _block(where):
    return next(block for name, block in _blocks() if name == where)


def _resolve(block, inputs=None, matrix=None, **github):
    return {
        key: _evaluate(block.get(key), inputs, matrix, **github) for key in ("group", "queue", "cancel-in-progress")
    }


def _triggered(events):
    for event, spec in events.items():
        if event == "workflow_call":
            continue
        spec = spec if event == "push" and spec else {}
        for ref in REFS:
            if _runs_on(spec, ref.removeprefix("refs/heads/")):
                yield event, ref


def _required_context(event: str, ref: str, spec: Any) -> bool:
    if event == "pull_request_target" and isinstance(spec, dict) and spec.get("types") == ["dequeued"]:
        return False
    return event in REQUIRED or (event, ref) == ("push", "refs/heads/dev")


CI = "tcc-main-ci[bot]"


def _contexts(where: str, required_only: bool = False) -> Iterator[dict[str, Any]]:
    filename = where.split(":")[0]
    workflow = _workflow(filename)
    runners = [(workflow["name"], workflow[True])]
    if "workflow_call" in workflow[True]:
        runners += [
            (_workflow(caller)["name"], _workflow(caller)[True])
            for caller in CALLERS
            if filename not in CALLED_LANES
            or any(job.get("uses") == f"./.github/workflows/{filename}" for job in _workflow(caller)["jobs"].values())
        ]
    for title, events in runners:
        for (event, ref), run_id in product(_triggered(events), (1000, 1003, 1006)):
            if required_only and not _required_context(event, ref, events[event]):
                continue
            started = {"actor": CI, "triggering_actor": CI, "run_attempt": 1}
            yield {"event_name": event, "ref": ref, "workflow": title, "run_id": run_id, **started}


def _is_lane(group):
    return str(group).startswith(("hosted-lane-", "mutation-lane-"))


def _open(events):
    push = events.get("push") or {}
    return "workflow_dispatch" in events or ("push" in events and push.get("branches") != ["dev"])


@pytest.mark.feature("hosted-lane-users-pinned")
def test_every_non_required_trigger_is_on_a_lane_or_excluded_with_a_reason() -> None:
    open_triggers = {path.name for path in _WORKFLOWS.glob("*.yml") if _open(_workflow(path.name)[True])}
    users = {where.split(":")[0] for where in LANE_USERS}
    assert not users & set(EXCLUDED)
    assert set(EXCLUDED) <= open_triggers
    assert open_triggers <= users | set(EXCLUDED)
    assert {where for where, block in _blocks() if "hosted-lane" in str(block["group"])} == LANE_USERS | set(
        CALLED
    ) | CALLED_LANES
    assert not [where for where, block in _blocks() if "mutation-lane" in str(block["group"])]


@pytest.mark.parametrize("where", sorted(CALLED))
def test_a_called_only_lane_block_never_resolves_to_a_lane(where):
    assert set(_workflow(where.split(":")[0])[True]) == {"workflow_call"}
    contexts = list(_contexts(where))
    assert contexts
    for github in contexts:
        resolved = _resolve(_block(where), **github)
        assert not _is_lane(resolved["group"]), (where, github)
        assert resolved["queue"] == "single", (where, github)


def test_every_lane_user_names_the_same_three_lanes():
    for where, block in _blocks():
        if "hosted-lane" in str(block["group"]):
            assert str(block["group"]).count("hosted-lane") == 1, where
            assert LANE in block["group"], where


@pytest.mark.feature("hosted-lane-users-pinned")
def test_a_run_on_a_lane_queues_and_is_never_cancelled() -> None:
    seen = set()
    assert set(SERIAL) <= {(where, str(block.get("group"))) for where, block in _blocks()}
    for where, block in _blocks():
        for github in _contexts(where):
            resolved = _resolve(block, **github)
            if _is_lane(resolved["group"]):
                seen.add(where)
                assert resolved["queue"] == "max", (where, github)
                assert not resolved["cancel-in-progress"], (where, github)
            elif (where, str(block.get("group"))) in SERIAL or (where, resolved["group"]) in (
                ("proofs.yml", f"focused-proof-{github['run_id']}"),
                *(("test.yml", f"tests-dispatch-lane-{lane}") for lane in "abc"),
            ):
                assert resolved["queue"] == "max" and not resolved["cancel-in-progress"], (where, github)
            else:
                dev_push = (github["event_name"], github["ref"]) == ("push", "refs/heads/dev")
                assert resolved["queue"] in (None, "single") or dev_push, (where, github)
    assert seen == LANE_USERS | CALLED_LANES


def test_no_required_run_or_its_callee_ever_reaches_a_lane() -> None:
    checked = 0
    for where, block in _blocks():
        for github in _contexts(where, required_only=True):
            checked += 1
            assert not _is_lane(_resolve(block, **github)["group"]), (where, github)
    assert checked


@pytest.mark.feature("queue-retry-releases-runner")
@pytest.mark.parametrize(
    ("events", "required"),
    [
        ({"pull_request_target": {"types": ["dequeued"]}}, False),
        ({"pull_request_target": None}, True),
        ({"pull_request_target": {}}, True),
        ({"pull_request_target": {"types": None}}, True),
        ({"pull_request_target": {"types": []}}, True),
        ({"pull_request_target": {"types": "dequeued"}}, True),
        ({"pull_request_target": {"types": ["opened"]}}, True),
        ({"pull_request_target": {"types": ["synchronize"]}}, True),
        ({"pull_request_target": {"types": ["dequeued", "opened"]}}, True),
        ({"pull_request_target": {"types": ["DEQUEUED"]}}, True),
        ({"pull_request_target": {"types": ["unknown"]}}, True),
        ({"pull_request": {"types": ["dequeued"]}}, True),
        ({"merge_group": None}, True),
        ({"push": {"branches": ["dev"]}}, True),
    ],
    ids=[
        "dequeued",
        "null",
        "default",
        "null-types",
        "empty",
        "scalar",
        "opened",
        "synchronize",
        "mixed",
        "uppercase",
        "unknown",
        "ordinary-pull",
        "queue",
        "dev",
    ],
)
def test_only_explicit_dequeued_recovery_is_outside_required_lane_contexts(
    monkeypatch: pytest.MonkeyPatch, events: dict[str, Any], required: bool
) -> None:
    def workflow(name: str) -> dict[str | bool, Any]:
        return {"name": "Recovery", True: events}

    monkeypatch.setitem(globals(), "_workflow", workflow)
    contexts = list(_contexts("recovery.yml:retry"))
    assert contexts
    assert list(_contexts("recovery.yml:retry", required_only=True)) == (contexts if required else [])


@pytest.mark.feature("queue-retry-releases-runner")
def test_a_reusable_recovery_keeps_its_ordinary_callers_required_contexts(monkeypatch: pytest.MonkeyPatch) -> None:
    workflows = {
        "recovery.yml": {
            "name": "Recovery",
            True: {"workflow_call": None, "pull_request_target": {"types": ["dequeued"]}},
        },
        "caller.yml": {"name": "Caller", True: {"pull_request_target": {"types": ["opened"]}}},
    }

    def workflow(name: str) -> dict[str | bool, Any]:
        return workflows[name]

    monkeypatch.setitem(globals(), "_workflow", workflow)
    monkeypatch.setitem(globals(), "CALLERS", ["caller.yml"])
    contexts = list(_contexts("recovery.yml:retry"))
    assert any(context["workflow"] == "Recovery" for context in contexts)
    required = [context for context in contexts if context["workflow"] == "Caller"]
    assert required
    assert list(_contexts("recovery.yml:retry", required_only=True)) == required


@pytest.mark.parametrize(("where", "prefix"), [("lost-runner.yml", "hosted-lane"), ("test.yml", "tests-dispatch-lane")])
def test_the_run_id_last_digit_spreads_runs_over_three_lanes(where: str, prefix: str) -> None:
    block = _block(where)
    lanes = [_resolve(block, event_name="workflow_dispatch", run_id=run_id)["group"] for run_id in range(1000, 1010)]
    assert lanes == [f"{prefix}-a"] * 3 + [f"{prefix}-b"] * 3 + [f"{prefix}-c"] * 4


@pytest.mark.feature("hosted-lane-users-pinned")
def test_a_tests_run_started_by_hand_on_a_branch_shares_no_group_with_another_workflow() -> None:
    def started(ref: str) -> set[str]:
        block = _block("test.yml")
        return {
            _resolve(
                block,
                {"head": "a" * 40},
                event_name="workflow_dispatch",
                ref=ref,
                actor="tcc-main-ci[bot]",
                triggering_actor="tcc-main-ci[bot]",
                run_attempt=2,
                run_id=run_id,
                event={},
            )["group"]
            for run_id in range(1000, 1010)
        }

    others = {
        _resolve(block, **github)["group"]
        for where, block in _blocks()
        if where.split(":")[0] != "test.yml"
        for github in _contexts(where)
    }
    assert {"hosted-lane-a", "hosted-lane-b", "hosted-lane-c"} <= others
    assert started("refs/heads/task") == {f"tests-dispatch-lane-{lane}" for lane in "abc"}
    assert not started("refs/heads/task") & others
    assert started("refs/heads/dev") == {"promotion-dev"}


@pytest.mark.feature("focused-proofs-never-wait-on-a-lane")
def test_every_proof_dispatch_runs_in_its_own_focused_proof_group_and_never_waits_on_a_lane() -> None:
    block = _block("proofs.yml")
    options = _workflow("proofs.yml")[True]["workflow_dispatch"]["inputs"]["proof"]["options"]
    assert {"semgrep", "tests"} <= set(options)
    github = {"event_name": "workflow_dispatch", "ref": "refs/heads/diffcheck/plant", "workflow": "Proofs"}
    for run_id, proof in product(range(1000, 1010), options):
        resolved = _resolve(block, inputs={"proof": proof}, run_id=run_id, **github)
        assert resolved == {"group": f"focused-proof-{run_id}", "queue": "max", "cancel-in-progress": False}, proof


@pytest.mark.feature("gate-required-status-runs-in-its-own-head-group")
def test_the_gate_required_status_runs_in_one_own_group_per_reported_head_and_never_on_a_lane() -> None:
    block = _block("gate-required.yml")
    heads = ("a" * 40, "b" * 40, "a" * 40)
    resolved = [
        _resolve(block, event_name="workflow_run", run_id=run_id, event={"workflow_run": {"head_sha": head}})
        for run_id, head in zip((1000, 1003, 1006), heads)
    ]
    assert resolved == [
        {"group": f"gate-required-status-{head}", "queue": "max", "cancel-in-progress": False} for head in heads
    ]
    assert "\n  cancel-in-progress: false\n" in (_WORKFLOWS / "gate-required.yml").read_text()


def test_a_pull_request_mutation_job_never_holds_a_lane_that_proofs_or_dispatches_wait_on() -> None:
    jobs = mutation_run.jobs()
    assert all("concurrency" not in jobs[job] for job in ("mutation-stats", "mutation-shard"))
    mutation: set[str] = set()
    for number in range(11300, 11310):
        github = {"event_name": "pull_request", "event": {"pull_request": {"number": number}}, "workflow": "Tests"}
        group = _resolve(_block("test.yml"), **github)["group"]
        assert group == f"tests-pull_request-{number}", group
        mutation.add(group)
    shared = {
        _resolve(block, **github)["group"]
        for where, block in _blocks()
        if where in LANE_USERS | {"test.yml"}
        for github in _contexts(where)
    }
    assert {"hosted-lane-a", "hosted-lane-b", "hosted-lane-c"} <= shared
    assert not mutation & shared


@pytest.mark.parametrize(("caller", "held"), [("Tests", "tests-dispatch-lane-a"), ("Proofs", "focused-proof-1000")])
def test_a_called_workflow_never_waits_on_its_callers_group(caller: str, held: str) -> None:
    github = {
        "event_name": "workflow_dispatch",
        "ref": "refs/heads/diffcheck/plant",
        "workflow": caller,
        "run_id": 1000,
    }
    assert _resolve(_block("test.yml" if caller == "Tests" else "proofs.yml"), **github)["group"] == held
    for name, (_, own) in DIRECT.items():
        assert _resolve(_block(name), **github) == {
            "group": f"{own}-1000",
            "queue": "single",
            "cancel-in-progress": None,
        }


def test_direct_dispatches_queue_on_a_lane():
    dispatch = {"event_name": "workflow_dispatch", "ref": "refs/heads/diffcheck/plant", "run_id": 1000}
    for name, (title, _) in DIRECT.items():
        assert _is_lane(_resolve(_block(name), workflow=title, **dispatch)["group"]), name
    assert _is_lane(_resolve(_block("test-leaks.yml"), workflow="Test leaks", **dispatch)["group"])
    assert _is_lane(_resolve(_block("swarm-node-image.yml"), workflow="Swarm worker image", **dispatch)["group"])
    schedule = {"event_name": "schedule", "ref": "refs/heads/dev", "workflow": "Test leaks", "run_id": 1000}
    assert _resolve(_block("test-leaks.yml"), **schedule) == {
        "group": "test-leaks-refs/heads/dev",
        "queue": "single",
        "cancel-in-progress": True,
    }


@pytest.mark.parametrize("name", ["startup-stages.yml", "worker-resources.yml"])
def test_a_measurement_branch_push_never_holds_a_lane_that_proof_dispatches_wait_on(name):
    title, own = DIRECT[name]
    push = {"event_name": "push", "ref": "refs/heads/task-branch", "workflow": title}
    for run_id in range(1000, 1010):
        assert _resolve(_block(name), run_id=run_id, **push) == {
            "group": f"{own}-refs/heads/task-branch",
            "queue": "single",
            "cancel-in-progress": None,
        }
    dispatch = {"event_name": "workflow_dispatch", "ref": "refs/heads/task-branch", "workflow": title, "run_id": 1000}
    assert _resolve(_block(name), **dispatch) == {"group": "hosted-lane-a", "queue": "max", "cancel-in-progress": None}


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_only_the_dev_push_worker_image_build_stays_uncapped_because_it_publishes_the_deploy_image(event):
    github = {"event_name": event, "ref": "refs/heads/dev", "workflow": "Swarm worker image", "run_id": 1000}
    resolved = _resolve(_block("swarm-node-image.yml"), **github)
    if event == "push":
        assert resolved == {"group": "swarm-node-image-refs/heads/dev", "queue": "single", "cancel-in-progress": False}
    else:
        assert resolved == {"group": "hosted-lane-a", "queue": "max", "cancel-in-progress": False}


def test_lane_titles_match_the_workflow_names():
    for name, (title, _) in DIRECT.items():
        assert _workflow(name)["name"] == title, name


def _guide_lane_users() -> set[str]:
    section = (_ROOT / "docs/ci-timing.md").read_text().split("\n## Proof dispatch lanes\n", 1)[1].split("\n## ", 1)[0]
    table = section.split("| Lane user | Workflow file | Runs on a lane |\n|---|---|---|\n", 1)[1].split("\n\n", 1)[0]
    return {":".join(re.findall(r"`([^`]+)`", row.split(" | ")[1])) for row in table.splitlines()}


@pytest.mark.feature("hosted-lane-users-pinned")
def test_the_ci_timing_guide_lists_every_pinned_lane_user() -> None:
    assert _guide_lane_users() == LANE_USERS
