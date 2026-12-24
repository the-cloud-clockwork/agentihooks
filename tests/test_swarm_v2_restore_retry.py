import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.swarm_v2.checkpoints import model, native, restore, runtime
from scripts.swarm_v2.kubernetes import failures
from scripts.swarm_v2.kubernetes.replacement import Replacements
from scripts.swarm_v2.runtime.base import Outcome, Status
from tests import sv2_kub05_cases, test_swarm_v2_kubernetes_failures

pytestmark = pytest.mark.unit

cases: Any = cast(Any, sv2_kub05_cases)
ledgers: Any = cast(Any, test_swarm_v2_kubernetes_failures)
REFUSED_RESTORE = {"terminated": {"reason": "Error", "exitCode": 65}}


@pytest.fixture
def world() -> Iterator[Any]:
    world = cases.World()
    with world.clocked():
        controller, _ = world.controller()
        assert controller.acquire()
        world.live = controller
        world.old = world.launch(controller, world.fx["first"])
        yield world


class Pods:
    def __init__(self, world: Any) -> None:
        self.world, self.checkpoints = world, list[str]()

    def __call__(self, request: Any, agent: Any) -> Any:
        self.checkpoints.append(request.task["checkpoint"])
        start(self.world, agent.execution_id)
        return SimpleNamespace(outcome=Outcome("spawn", Status.OK, "kubernetes"))


def entry(world: Any, checkpoint_id: str, sequence: int, **changes: str) -> dict[str, Any]:
    found = {"checkpoint_id": checkpoint_id, "sequence": sequence, "status": "complete"}
    return {**found, "compatibility": world.fx["compatibility"], "continuation": "native", **changes}


def start(world: Any, execution_id: str) -> None:
    attempt = world.store.execution(cases.SLUG, execution_id)
    world.live.execute(world.request(world.live, attempt))
    world.show(attempt, "running", world.fx["first"]["replacement_node"])


def refuse(world: Any, recovery: Any, execution_id: str) -> Any:
    pod = world.api.objects[f"swarm-{execution_id}"]
    pod["status"] = {"phase": "Failed", "containerStatuses": [{"name": "agent", "state": REFUSED_RESTORE}]}
    world.reconcile(recovery)
    return recovery.decision(execution_id)


def lose(world: Any, recovery: Any, checkpoints: list[dict[str, Any]]) -> Any:
    world.checkpoints.by_execution[world.old.execution_id] = checkpoints
    world.show(world.old, "oom_killed")
    world.reconcile(recovery)
    return recovery.decision(world.old.execution_id)


def recorded(world: Any) -> dict[str, tuple[str, str, str]]:
    raw = world.store.redis.hgetall(world.store.key(cases.SLUG, "attempt-restore-attempts"))
    rows = {execution_id: json.loads(row) for execution_id, row in raw.items()}
    return {name: (row["source"], row["checkpoint_id"], row["result"]) for name, row in rows.items()}


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_a_refused_restore_is_retried_from_the_next_older_checkpoint_until_it_verifies(world: Any) -> None:
    recovery, ledger, pods = world.recovery(world.live), ledgers._Ledger(), Pods(world)
    replacements = Replacements(recovery, pods, ledger, placed=True)
    old = world.old.execution_id
    entries = [entry(world, "older", 1), entry(world, "partial", 2, status="partial"), entry(world, "newest", 3)]

    first = lose(world, recovery, entries).replacement
    replacements()
    retry = refuse(world, recovery, first)
    replacements()

    assert (retry.reason, retry.mode, retry.checkpoint) == ("restore_refused", "resume", "older")
    assert pods.checkpoints == ["newest", "older"]
    assert recovery.fence(first)["archive_watermark"] == 0
    directive = recovery.restore(retry.replacement)
    assert directive == {
        "checkpoint_id": "older",
        "recovery": "native",
        "session_id": world.fx["first"]["native_session"],
        "watermark": world.fx["first"]["archive_watermark"],
    }
    assert ledger.rows[0]["awaiting"] == "recovery_pending"
    assert recorded(world) == {first: (old, "newest", "restore_refused"), retry.replacement: (old, "older", "accepted")}

    recovery.confirm(retry.replacement, {**directive, "command": []})
    replacements()

    assert ledger.rows[0]["awaiting"] == ""
    assert (ledger.rows[0]["recovery"]["checkpoint_id"], ledger.rows[0]["recovery"]["status"]) == ("older", "verified")
    assert recorded(world)[retry.replacement] == (old, "older", "verified")
    assert world.occupant().execution_id == retry.replacement


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_the_retry_stops_after_three_refused_checkpoints_and_resume_takes_the_next(world: Any) -> None:
    recovery = world.recovery(world.live)
    decision = lose(world, recovery, [entry(world, f"ckpt-{number}", number) for number in range(1, 5)])
    tried = [decision.checkpoint]
    for _ in range(2):
        start(world, decision.replacement)
        decision = refuse(world, recovery, decision.replacement)
        tried.append(decision.checkpoint)
    start(world, decision.replacement)
    waiting = refuse(world, recovery, decision.replacement)

    assert tried == ["ckpt-4", "ckpt-3", "ckpt-2"]
    assert (waiting.mode, waiting.replacement) == ("recovery_pending", "")
    assert world.occupant().state == "awaiting-decision"
    assert [row[2] for row in recorded(world).values()] == ["restore_refused"] * 3
    assert [row["checkpoint_id"] for row in recovery.remaining(waiting.execution_id)] == ["ckpt-1"]
    assert recovery.decide(waiting.execution_id, "resume").checkpoint == "ckpt-1"


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_the_seat_waits_when_no_older_checkpoint_is_left(world: Any) -> None:
    recovery = world.recovery(world.live)
    first = lose(world, recovery, [entry(world, "only", 1)]).replacement
    start(world, first)

    assert refuse(world, recovery, first).mode == "recovery_pending"
    assert recovery.remaining(first) == []
    assert recovery.unavailable(world.occupant(), "resume") == failures.NO_CHECKPOINT
    assert recovery.unavailable(world.occupant(), "fresh") == ""


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_a_refused_context_restore_is_retried_as_context(world: Any) -> None:
    recovery = world.recovery(world.live)
    recovery.pause(True)
    lose(world, recovery, [entry(world, "older", 1), entry(world, "newest", 2, continuation="context")])
    recovery.pause(False)
    first = recovery.decide(world.old.execution_id, "context").replacement
    start(world, first)
    retry = refuse(world, recovery, first)

    directive = recovery.restore(retry.replacement)
    assert (directive["checkpoint_id"], directive["recovery"], directive["session_id"]) == (
        "older",
        "reconstructed",
        "",
    )


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_a_paused_recovery_waits_and_resume_restores_natively_from_the_older_checkpoint(world: Any) -> None:
    recovery = world.recovery(world.live)
    first = lose(world, recovery, [entry(world, "older", 1), entry(world, "newest", 2)]).replacement
    start(world, first)
    recovery.pause(True)

    assert refuse(world, recovery, first).mode == "recovery_pending"
    shown = recovery.material(first)
    assert shown["checkpoint"]["checkpoint_id"] == "older"
    assert shown["choices"] == {"native": "", "context": "", "fresh": ""}
    assert shown["refused"] == [{"checkpoint_id": "newest", "sequence": 2, "diagnosis": failures.WORKER_REFUSED}]
    retry = recovery.decide(first, "resume")
    directive = recovery.restore(retry.replacement)
    assert (directive["checkpoint_id"], directive["recovery"]) == ("older", "native")


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_a_replacement_lost_for_another_reason_waits_and_resume_reuses_its_checkpoint(world: Any) -> None:
    recovery = world.recovery(world.live)
    first = lose(world, recovery, [entry(world, "older", 1), entry(world, "newest", 2)]).replacement
    start(world, first)
    world.show(world.store.execution(cases.SLUG, first), "evicted")
    world.reconcile(recovery)

    assert recovery.decision(first).mode == "recovery_pending"
    assert recorded(world)[first] == (world.old.execution_id, "newest", "evicted")
    assert recovery.decide(first, "resume").checkpoint == "newest"


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_a_checkpoint_refused_under_another_worker_image_is_offered_again(world: Any) -> None:
    recovery = world.recovery(world.live)
    first = lose(world, recovery, [entry(world, "only", 1)]).replacement
    start(world, first)
    refuse(world, recovery, first)
    recovery.compatibility = "worker-image-next"
    world.checkpoints.by_execution[world.old.execution_id] = [
        entry(world, "only", 1, compatibility="worker-image-next")
    ]

    assert recovery.decide(first, "resume").checkpoint == "only"


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_a_replacement_with_checkpoints_of_its_own_recovers_from_them(world: Any) -> None:
    recovery = world.recovery(world.live)
    first = lose(world, recovery, [entry(world, "source", 9)]).replacement
    start(world, first)
    world.checkpoints.by_execution[first] = [entry(world, "own", 1)]
    world.show(world.store.execution(cases.SLUG, first), "application_exit")
    world.reconcile(recovery)

    assert recovery.decide(first, "resume").checkpoint == "own"


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_a_checkpoint_that_does_not_verify_is_refused_as_that_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corrupt = model.Verdict(model.INCOMPLETE, model.NONE, "corrupt_object")
    validator: Any = SimpleNamespace(verify=lambda checkpoint_id: corrupt)  # pyright: ignore
    qualifier: Any = SimpleNamespace(validator=validator)
    directive = {"checkpoint_id": "newest", "recovery": "native", "session_id": "session", "watermark": 1}
    monkeypatch.setattr(runtime, "worker_store", lambda *launch: None)  # pyright: ignore
    monkeypatch.setattr(runtime.model, "Validator", lambda store: validator)  # pyright: ignore

    with pytest.raises(restore.CheckpointRefused, match="^corrupt_object$"):
        restore.Restorer(qualifier).restore(
            restore.Directive.parse(directive), tmp_path / "tree", tmp_path / "home", tmp_path, "2.1.0"
        )
    with pytest.raises(restore.CheckpointRefused, match="^corrupt_object$"):
        runtime.prepare({"restore": directive}, tmp_path)


@pytest.mark.feature("restore-retry-older-checkpoint")
def test_a_replacement_that_ran_unconfirmed_waits_and_keeps_the_session_of_the_lost_attempt(world: Any) -> None:
    recovery = world.recovery(world.live)
    first = lose(world, recovery, [entry(world, "newest", 1)]).replacement
    start(world, first)
    world.store.put_agent(cases.SLUG, replace(world.occupant(), conversation_id="own-session"))
    world.show(world.store.execution(cases.SLUG, first), "application_exit")
    world.reconcile(recovery)

    assert recovery.decision(first).mode == "recovery_pending"
    assert recovery.fence(first)["native_session"] == world.fx["first"]["native_session"]
    retry = recovery.decide(first, "resume")
    assert recovery.restore(retry.replacement)["session_id"] == world.fx["first"]["native_session"]


@pytest.mark.feature("restore-retry-older-checkpoint")
@pytest.mark.parametrize("cause", ["version_changed", "unqualified_version", "unqualified_harness"])
def test_a_worker_that_cannot_resume_natively_refuses_without_blaming_the_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    verified = model.Verdict(model.COMPLETE, model.NATIVE, model.NATIVE, authoritative=True)
    validator: Any = SimpleNamespace(verify=lambda checkpoint_id: verified)  # pyright: ignore
    refusal = native.Unavailable("claude", cause)
    qualifier: Any = SimpleNamespace(validator=validator, restore=lambda *launch: refusal)  # pyright: ignore
    document = {"native_session_id": "session", "transcript_durable_cursor": {"sequence": 1}}
    monkeypatch.setattr(restore.Restorer, "_manifest", lambda self, checkpoint_id: document)  # pyright: ignore
    directive = restore.Directive("newest", "native", "session", 1)

    with pytest.raises(restore.RestoreRefused, match=f"^{cause}$") as raised:
        restore.Restorer(qualifier).restore(directive, tmp_path / "tree", tmp_path / "home", tmp_path, "9.0.0")
    assert not isinstance(raised.value, restore.CheckpointRefused)
