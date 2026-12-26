import json

import pytest

from scripts.swarm.store import AgentRecord
from tests import sv2_ldg02_cases
from tests.sv2_ldg05_cases import World

pytestmark = pytest.mark.unit

SLUG = "fixture"


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return World(monkeypatch)


@pytest.fixture
def worker(world):
    return world.worker()


def refused(action):
    from scripts.swarm_v2.auth_context import GrantRefused

    with pytest.raises(GrantRefused) as caught:
        action()
    return caught.value.error_class, str(caught.value)


def route(world, token, method, path, body=None):
    return world.commands_api.route(method, path, f"Bearer {token}", body)


def poll(world, agent, token):
    return route(world, token, "GET", f"/v2/executions/{agent.execution_id}/commands")


def ack(world, agent, token, command, payload_digest=None):
    body = {"payload_digest": payload_digest or command["payload_digest"]}
    return route(
        world, token, "POST", f"/v2/executions/{agent.execution_id}/commands/{command['command_id']}/ack", body
    )


def complete(world, agent, token, command, outcome):
    path = f"/v2/executions/{agent.execution_id}/commands/{command['command_id']}/complete"
    return route(world, token, "POST", path, {"outcome": outcome})


def detail(status, error_class, message, retry="new_request"):
    return status, {"error_class": error_class, "operation_id": "unknown", "retry": retry, "message": message}


def test_issue_assigns_an_immutable_id_and_payload_digest_bound_to_generation_and_expiry(world, worker):
    from uuid import NAMESPACE_URL, uuid5

    from scripts.swarm_v2.runtime.operations import digest

    agent, _ = worker
    command = world.issue(agent, "answer", "answer-1", {"text": "Use the second plan"})
    assert command == {
        "command_id": f"cmd-{uuid5(NAMESPACE_URL, json.dumps([SLUG, agent.execution_id, 'answer-1'])).hex}",
        "execution_id": agent.execution_id,
        "generation": agent.generation,
        "kind": "answer",
        "payload": {"text": "Use the second plan"},
        "payload_digest": digest({"kind": "answer", "payload": {"text": "Use the second plan"}}),
        "issued_at_ms": 1000,
        "expires_at_ms": 1050,
        "state": "issued",
        "accepted_at_ms": None,
        "completed_at_ms": None,
        "outcome": None,
    }
    world.later(5)
    assert world.issue(agent, "answer", "answer-1", {"text": "Use the second plan"}) == command
    assert world.queue.outcome(agent.execution_id, command["command_id"]) == command
    assert refused(lambda: world.issue(agent, "answer", "answer-1", {"text": "Use the first plan"})) == (
        "revision_conflict",
        "the command key was issued with another payload",
    )
    assert refused(lambda: world.issue(agent, "stop", "answer-1")) == (
        "revision_conflict",
        "the command key was issued with another payload",
    )
    assert (
        world.issue(agent, "answer", "answer-2", {"text": "Use the second plan"})["command_id"] != command["command_id"]
    )


def test_issue_validates_kind_payload_key_and_expiry_before_writing(world, worker):
    agent, _ = worker
    before = world.protected()
    issue = world.queue.issue
    invalid = [
        lambda: issue(agent.execution_id, agent.generation, "reboot", {}, "k", 10),
        lambda: issue(agent.execution_id, agent.generation, "answer", {}, "k", 10),
        lambda: issue(agent.execution_id, agent.generation, "answer", {"text": ""}, "k", 10),
        lambda: issue(agent.execution_id, agent.generation, "answer", {"text": 3}, "k", 10),
        lambda: issue(agent.execution_id, agent.generation, "answer", {"text": "a", "extra": 1}, "k", 10),
        lambda: issue(agent.execution_id, agent.generation, "drain", {"reason": "x"}, "k", 10),
        lambda: issue(agent.execution_id, agent.generation, "drain", [], "k", 10),
        lambda: issue(agent.execution_id, agent.generation, "drain", {}, "", 10),
        lambda: issue(agent.execution_id, agent.generation, "drain", {}, 5, 10),
        lambda: issue(agent.execution_id, agent.generation, "drain", {}, "k", 0),
        lambda: issue(agent.execution_id, agent.generation, "drain", {}, "k", 900_001),
        lambda: issue(agent.execution_id, agent.generation, "drain", {}, "k", 10.0),
        lambda: issue(agent.execution_id, agent.generation, "drain", {}, "k", True),
    ]
    assert [refused(action)[0] for action in invalid] == ["invalid_request"] * len(invalid)
    assert refused(invalid[0])[1] == "unknown command kind"
    assert refused(invalid[1])[1] == "an answer needs non-empty text and nothing else"
    assert refused(invalid[5])[1] == "this command kind takes no payload"
    assert refused(invalid[7])[1] == "a command key is required"
    assert refused(invalid[9])[1] == "the expiry must be between 1 and 900000 milliseconds"
    assert refused(lambda: issue(agent.execution_id, agent.generation + 1, "drain", {}, "k", 10)) == (
        "stale_generation",
        "the execution is not the current occupant of its seat",
    )
    assert refused(lambda: issue("missing", 1, "drain", {}, "k", 10))[0] == "stale_generation"
    assert world.issue(agent, "cancel", "k")["expires_at_ms"] == 1050
    assert issue(agent.execution_id, agent.generation, "stop", {}, "max", 900_000)["expires_at_ms"] == 901_000
    assert issue(agent.execution_id, agent.generation, "drain", {}, "min", 1)["expires_at_ms"] == 1001
    world.store.redis.delete(world.queue.key(agent.execution_id))
    assert world.protected() == before


def test_rollback_stops_issuing_disabled_kinds_while_existing_commands_finish(world, worker):
    from scripts.swarm_v2.api.commands import CommandQueue

    agent, token = worker
    drain = world.issue(agent, "drain", "drain-1")
    world.queue = CommandQueue(world.store, SLUG, kinds=frozenset({"answer"}))
    world.commands_api = world.restarted()
    assert refused(lambda: world.issue(agent, "drain", "drain-2")) == (
        "forbidden_scope",
        "new commands of this kind are not issued",
    )
    assert world.issue(agent, "drain", "drain-1") == drain
    assert ack(world, agent, token, drain)[0] == 200
    outcome = {"status": "checkpointed", "checkpoint": "refs/checkpoints/rollback"}
    assert complete(world, agent, token, drain, outcome)[0] == 200
    assert world.queue.outcome(agent.execution_id, drain["command_id"])["state"] == "completed"


def test_an_unknown_command_has_no_outcome_and_an_unacknowledged_one_expires_on_read(world, worker):
    agent, _ = worker
    assert world.queue.outcome(agent.execution_id, "cmd-missing") is None
    command = world.issue(agent, "stop", "stop-1")
    world.later(49)
    assert world.state(agent, command) == "issued"
    world.later(1)
    assert world.state(agent, command) == "expired"
    key = world.store.key(SLUG, "worker-commands", agent.execution_id)
    stored = json.loads(world.store.redis.hget(key, command["command_id"]))
    assert stored["state"] == "issued"


def test_poll_returns_the_oldest_live_commands_up_to_the_limit(world, worker):
    agent, token = worker
    first = world.issue(agent, "cancel", "a")
    world.later(1)
    second = world.issue(agent, "answer", "b", {"text": "yes"})
    world.later(1)
    third = world.issue(agent, "stop", "c")
    status, reply = poll(world, agent, token)
    assert status == 200
    assert reply == {"execution_id": agent.execution_id, "commands": [first, second], "poll_interval_ms": 10}
    assert ack(world, agent, token, first)[0] == 200
    assert complete(world, agent, token, first, {"status": "succeeded"})[0] == 200
    world.later(10)
    assert poll(world, agent, token)[1]["commands"] == [second, third]
    assert ack(world, agent, token, second)[0] == 200
    world.later(40)
    assert [(c["command_id"], c["state"]) for c in poll(world, agent, token)[1]["commands"]] == [
        (second["command_id"], "accepted")
    ]


def test_polls_faster_than_the_interval_are_refused_for_a_retry(world, worker):
    agent, token = worker
    assert poll(world, agent, token)[0] == 200
    world.later(9)
    assert poll(world, agent, token) == detail(429, "rate_limited", "poll again in 1 ms", "same_request")
    world.later(1)
    assert poll(world, agent, token)[0] == 200
    assert world.store.redis.hget(world.store.key(SLUG, "worker-command-polls"), agent.execution_id) == "1010"


def test_the_api_rejects_bad_settings(world):
    from scripts.swarm_v2.api.commands import CommandsAPI

    for interval, limit in ((0, 1), (1, 0), (1.0, 1), (1, True)):
        with pytest.raises(ValueError) as caught:
            CommandsAPI(world.grants, world.queue, interval, limit)
        assert str(caught.value) == "poll interval and limit must be positive integers"
    smallest = CommandsAPI(world.grants, world.queue, 1, 1)
    assert (smallest.poll_interval_ms, smallest.poll_limit) == (1, 1)
    api = CommandsAPI(world.grants, world.queue)
    assert (api.poll_interval_ms, api.poll_limit) == (1000, 10)


def test_endpoints_refuse_missing_credentials_other_executions_and_unknown_paths(world, worker):
    agent, token = worker
    other, other_token = world.worker("eng-2@fixture", "other")
    command = world.issue(other, "stop", "stop-1")
    base = f"/v2/executions/{other.execution_id}/commands"
    assert world.commands_api.route("GET", base, "", None) == detail(
        401, "unauthenticated", "a bearer credential is required"
    )
    forbidden = detail(403, "forbidden_scope", "the path names another execution")
    assert route(world, token, "GET", base) == forbidden
    assert route(world, token, "POST", f"{base}/{command['command_id']}/ack", {}) == forbidden
    assert route(world, token, "POST", f"{base}/x/retry", {}) == detail(
        404, "invalid_request", "no such command endpoint"
    )
    assert route(world, token, "PUT", f"{base}/x/ack", {}) == detail(404, "invalid_request", "no such command endpoint")
    assert route(world, token, "POST", base, {}) == detail(404, "invalid_request", "no such command endpoint")
    assert world.state(other, command) == "issued"


def test_ack_records_receipt_once_and_replays_the_stored_acceptance(world, worker):
    from scripts.swarm_v2.api.commands import worker_command_ack_lag_seconds

    agent, token = worker
    command = world.issue(agent, "answer", "answer-1", {"text": "yes"})
    world.later(7)
    status, accepted = ack(world, agent, token, command)
    assert (status, accepted) == (200, {**command, "state": "accepted", "accepted_at_ms": 1007})
    world.later(3)
    assert ack(world, agent, token, command) == (200, accepted)
    assert worker_command_ack_lag_seconds(world.store, SLUG) == [0.007]
    assert ack(world, agent, token, command, "0" * 64) == detail(
        409, "revision_conflict", "the acknowledgement names another payload"
    )
    missing = {**command, "command_id": "cmd-missing"}
    assert ack(world, agent, token, missing) == detail(404, "not_found", "no such command for this execution")
    for body in (None, [], {}, {"payload_digest": 3}):
        assert route(
            world, token, "POST", f"/v2/executions/{agent.execution_id}/commands/{command['command_id']}/ack", body
        ) == detail(400, "invalid_request", "an acknowledgement needs the payload digest")


def test_an_expired_command_is_never_accepted(world, worker):
    agent, token = worker
    command = world.issue(agent, "stop", "stop-1")
    world.later(49)
    early = world.issue(agent, "cancel", "cancel-1")
    world.later(1)
    before = world.protected()
    assert ack(world, agent, token, command) == detail(410, "expired", "the command expired before it was acknowledged")
    assert world.protected() == before
    assert ack(world, agent, token, early)[0] == 200


def test_completion_is_separate_from_acceptance_and_validated_per_kind(world, worker):
    agent, token = worker
    drain = world.issue(agent, "drain", "drain-1")
    stop = world.issue(agent, "stop", "stop-1")
    not_acked = detail(409, "revision_conflict", "the command was not acknowledged")
    assert complete(world, agent, token, drain, {"status": "checkpointed", "checkpoint": "c"}) == not_acked
    ack(world, agent, token, drain)
    ack(world, agent, token, stop)
    bad = detail(400, "invalid_request", "the outcome does not fit the command kind")
    for outcome in (
        None,
        {"status": "succeeded"},
        {"status": "checkpointed"},
        {"status": "checkpointed", "checkpoint": ""},
        {"status": "checkpointed", "checkpoint": 1},
    ):
        assert complete(world, agent, token, drain, outcome) == bad
    assert complete(world, agent, token, stop, {"status": "checkpointed", "checkpoint": "c"}) == bad
    world.later(60)
    status, done = complete(world, agent, token, drain, {"status": "checkpointed", "checkpoint": "c"})
    assert (status, done["state"], done["completed_at_ms"], done["accepted_at_ms"]) == (200, "completed", 1060, 1000)
    assert complete(world, agent, token, drain, {"status": "checkpointed", "checkpoint": "c"}) == (200, done)
    assert ack(world, agent, token, drain) == (200, done)
    assert complete(world, agent, token, drain, {"status": "failed"}) == detail(
        409, "revision_conflict", "the command already completed with another outcome"
    )
    assert complete(world, agent, token, stop, {"status": "failed", "detail": "x"})[1]["outcome"] == {
        "status": "failed",
        "detail": "x",
    }
    assert complete(world, agent, token, {"command_id": "cmd-missing"}, {"status": "failed"}) == detail(
        404, "not_found", "no such command for this execution"
    )


@pytest.mark.parametrize(
    ("kind", "payload", "status"),
    [
        ("drain", {}, "failed"),
        ("cancel", {}, "not_run"),
        ("answer", {"text": "yes"}, "not_run"),
        ("stop", {}, "not_run"),
    ],
)
def test_an_accepted_command_completes_as_a_failed_drain_or_as_not_run(
    world: World, worker: tuple[AgentRecord, str], kind: str, payload: dict[str, str], status: str
) -> None:
    agent, token = worker
    command = world.issue(agent, kind, "command-1", payload)
    accepted = ack(world, agent, token, command)[1]
    world.later(5)
    done = {**accepted, "state": "completed", "completed_at_ms": 1005, "outcome": {"status": status}}
    assert complete(world, agent, token, command, {"status": status}) == (200, done)
    assert world.queue.outcome(agent.execution_id, command["command_id"]) == done


def test_a_drain_never_completes_as_not_run(world: World, worker: tuple[AgentRecord, str]) -> None:
    agent, token = worker
    drain = world.issue(agent, "drain", "drain-1")
    ack(world, agent, token, drain)
    assert complete(world, agent, token, drain, {"status": "not_run"}) == detail(
        400, "invalid_request", "the outcome does not fit the command kind"
    )
    assert world.state(agent, drain) == "accepted"


def test_store_loss_and_write_contention_are_dependency_failures(world, worker, monkeypatch):
    from scripts.storage.errors import Changed
    from scripts.storage.errors import StoreGone as StoreLost

    agent, token = worker
    command = world.issue(agent, "stop", "stop-1")
    attempts = []
    real = world.store.redis.pipeline

    def contended(*args, **kwargs):
        pipe = real(*args, **kwargs)
        attempts.append(1)

        def watch(*keys):
            raise Changed("fixture contention")

        pipe.watch = watch
        return pipe

    monkeypatch.setattr(world.store.redis, "pipeline", contended)
    assert ack(world, agent, token, command) == detail(
        503, "dependency_unavailable", "commands kept changing; nothing was recorded", "same_request"
    )
    assert len(attempts) == 5
    monkeypatch.setattr(world.store.redis, "pipeline", real)

    def lost(*args):
        raise StoreLost("fixture store lost")

    monkeypatch.setattr(world.store.redis, "hvals", lost)
    assert poll(world, agent, token) == detail(
        503, "dependency_unavailable", "the command store is unavailable", "same_request"
    )


def test_one_contended_write_is_retried(world, worker, monkeypatch):
    from scripts.storage.errors import Changed

    agent, token = worker
    command = world.issue(agent, "stop", "stop-1")
    real = world.store.redis.pipeline
    contention = [Changed("fixture contention")]

    def once(*args, **kwargs):
        pipe = real(*args, **kwargs)
        original = pipe.watch

        def watch(*keys):
            if contention:
                raise contention.pop()
            return original(*keys)

        pipe.watch = watch
        return pipe

    monkeypatch.setattr(world.store.redis, "pipeline", once)
    assert ack(world, agent, token, command)[1]["state"] == "accepted"


def test_routes_send_command_paths_to_the_command_api(world, worker):
    from scripts.swarm_v2.api.server import Routes

    agent, token = worker
    calls = []

    class Recorder:
        def __init__(self, name):
            self.name = name

        def route(self, *args):
            calls.append(self.name)
            return 200, {}

    routes = Routes(Recorder("executions"), Recorder("tasks"), Recorder("commands"))
    for path in (
        f"/v2/executions/{agent.execution_id}/commands",
        f"/v2/executions/{agent.execution_id}/commands/cmd-x/ack",
        f"/v2/executions/{agent.execution_id}/heartbeat",
        "/v2/tasks/task",
    ):
        routes.route("GET", path, "", None)
    assert calls == ["commands", "commands", "executions", "tasks"]
    calls.clear()
    Routes(Recorder("executions"), Recorder("tasks")).route(
        "GET", f"/v2/executions/{agent.execution_id}/commands", "", None
    )
    assert calls == ["executions"]


def test_adding_the_command_api_leaves_the_preceding_execution_protocol_unchanged(world, worker):
    from scripts.swarm_v2.api.server import Routes

    agent, token = worker
    before = Routes(world.api, None)
    after = Routes(world.api, None, world.commands_api)
    auth = f"Bearer {token}"
    heartbeat = f"/v2/executions/{agent.execution_id}/heartbeat"
    commands = f"/v2/executions/{agent.execution_id}/commands"
    assert before.route("PUT", heartbeat, auth, world.beat(agent, 1)) == after.route(
        "PUT", heartbeat, auth, world.beat(agent, 1)
    )
    assert before.route("GET", commands, auth, None) == (
        404,
        {
            "error_class": "invalid_request",
            "operation_id": "unknown",
            "retry": "new_request",
            "message": "no such execution endpoint",
        },
    )
    assert after.route("GET", commands, auth, None)[0] == 200


def test_a_concurrent_poll_that_loses_the_stamp_is_rate_limited(world, worker, monkeypatch):
    from scripts.storage.errors import Changed

    agent, token = worker
    real = world.store.redis.pipeline

    def raced(*args, **kwargs):
        pipe = real(*args, **kwargs)

        def execute(*args, **kwargs):
            raise Changed("fixture concurrent poll")

        pipe.execute = execute
        return pipe

    monkeypatch.setattr(world.store.redis, "pipeline", raced)
    assert poll(world, agent, token) == detail(429, "rate_limited", "poll again in 10 ms", "same_request")
    assert world.store.redis.hget(world.store.key(SLUG, "worker-command-polls"), agent.execution_id) is None


def test_an_expired_unacknowledged_command_cannot_be_completed(world, worker):
    agent, token = worker
    stop = world.issue(agent, "stop", "stop-1")
    world.later(50)
    assert complete(world, agent, token, stop, {"status": "succeeded"}) == detail(
        410, "expired", "the command expired before it was acknowledged"
    )


def test_the_ack_lag_measurement_keeps_only_the_newest_samples(world, worker, monkeypatch):
    from scripts.swarm_v2.api import commands
    from scripts.swarm_v2.api.commands import worker_command_ack_lag_seconds

    agent, token = worker
    monkeypatch.setattr(commands, "ACK_LAG_SAMPLES", 3)
    issued = [world.issue(agent, "cancel", f"cancel-{n}") for n in range(4)]
    for n, command in enumerate(issued):
        world.later(n + 1)
        ack(world, agent, token, command)
    assert worker_command_ack_lag_seconds(world.store, SLUG) == [0.003, 0.006, 0.01]


def test_a_superseded_execution_neither_polls_nor_gets_commands_and_its_successor_starts_empty(world, worker):
    agent, token = worker
    answer = world.issue(agent, "answer", "answer-1", {"text": "yes"})
    world.later(sv2_ldg02_cases.INPUTS["lease_ms"])
    successor, successor_token = world.worker(previous=agent.execution_id)
    assert poll(world, successor, successor_token)[1]["commands"] == []
    assert poll(world, agent, token)[1]["error_class"] == "stale_generation"
    assert ack(world, agent, token, answer)[1]["error_class"] == "stale_generation"
    assert refused(lambda: world.issue(agent, "answer", "answer-2", {"text": "yes"})) == (
        "stale_generation",
        "the execution is not the current occupant of its seat",
    )


def test_a_restarted_command_api_keeps_every_command_and_replays_its_outcome(world, worker):
    agent, token = worker
    answer = world.issue(agent, "answer", "answer-1", {"text": "yes"})
    accepted = ack(world, agent, token, answer)
    world.commands_api = world.restarted()
    assert ack(world, agent, token, answer) == accepted
    done = complete(world, agent, token, answer, {"status": "succeeded"})
    world.commands_api = world.restarted()
    assert complete(world, agent, token, answer, {"status": "succeeded"}) == done
    assert complete(world, agent, token, answer, {"status": "failed"})[1]["error_class"] == "revision_conflict"
