"""The time the operator typed is kept on the master's machine first and reaches the store once the store takes it."""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.unit
SLUG, NAME, AT = "demo", "master@abcdef-0001", 1_000_000


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    double: Any = import_module("tests.store_double")
    hook_redis: Any = import_module("scripts.swarm.hook_redis")
    errors: Any = import_module("scripts.storage.errors")
    server = double.StoreServer()
    redis = double.StoreDouble(server)

    def client(_environ: object = None) -> Any:
        if not server.connected:
            raise errors.StoreGone("nats did not answer a hook less than 15 s ago")
        return redis

    monkeypatch.setattr(hook_redis, "client", client)
    monkeypatch.setattr("scripts.swarm.safety_nudge.record", lambda _environ: None)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", SLUG)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", NAME)
    clock = SimpleNamespace(ms=AT)
    monkeypatch.setattr("hooks.context.swarm_heartbeat.time.time_ns", lambda: clock.ms * 1_000_000)

    def elsewhere() -> None:
        monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "another-machine")

    return SimpleNamespace(server=server, redis=redis, clock=clock, elsewhere=elsewhere)


def _held(rig: SimpleNamespace, at: int) -> bool:
    grace: Any = import_module("scripts.swarm.operator_grace")
    return grace.held(rig.redis, SLUG, NAME, at)


def _types(words: str) -> None:
    hook_manager: Any = import_module("hooks.hook_manager")
    hook_manager._keep_typed_time({"prompt": words})
    hook_manager._swarm_heartbeat("working", words)


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_a_time_the_store_refuses_still_holds_the_master_300_seconds(rig: SimpleNamespace) -> None:
    idle: Any = import_module("scripts.swarm.idle")
    idle.prompted(rig.redis, SLUG, NAME, AT - 200_000)
    rig.server.connected = False
    _types("where are we?")
    rig.server.connected = True
    assert idle.last_prompt(rig.redis, SLUG, NAME) == AT - 200_000
    assert _held(rig, AT + 299_999)
    assert not _held(rig, AT + 300_000)


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_a_time_that_arrives_late_counts_from_when_he_typed(rig: SimpleNamespace) -> None:
    hook_manager: Any = import_module("hooks.hook_manager")
    idle: Any = import_module("scripts.swarm.idle")
    rig.server.connected = False
    _types("where are we?")
    rig.server.connected = True
    rig.clock.ms = AT + 40_000
    hook_manager._swarm_heartbeat("working", payload={})
    hook_manager._swarm_heartbeat("idle", payload={})
    rig.elsewhere()
    assert idle.last_prompt(rig.redis, SLUG, NAME) == AT
    assert _held(rig, AT + 299_999)
    assert not _held(rig, AT + 300_000)


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_the_hive_sends_a_kept_time_when_no_tool_call_follows(rig: SimpleNamespace) -> None:
    idle: Any = import_module("scripts.swarm.idle")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    rig.server.connected = False
    _types("where are we?")
    rig.server.connected = True
    typed_time.resend(rig.redis)
    assert idle.last_prompt(rig.redis, SLUG, NAME) == AT
    idle.prompted(rig.redis, SLUG, NAME, AT + 5)
    typed_time.resend(rig.redis)
    assert idle.last_prompt(rig.redis, SLUG, NAME) == AT + 5


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_the_master_stays_when_neither_time_can_be_read(rig: SimpleNamespace) -> None:
    rig.server.connected = False
    assert _held(rig, AT + 900_000)
    rig.server.connected = True
    assert not _held(rig, AT + 900_000)


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_his_time_is_kept_before_any_other_step_of_the_prompt_hook(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook_manager: Any = import_module("hooks.hook_manager")
    typed_time: Any = import_module("scripts.swarm.typed_time")

    def cut(_payload: object) -> None:
        raise TimeoutError("the prompt hook was cut")

    monkeypatch.setattr(hook_manager, "_prompt_secrets", cut)
    with pytest.raises(TimeoutError):
        hook_manager._prompt_steps(SimpleNamespace(run=None), {"prompt": "where are we?"}, "s1")
    assert typed_time.last(SLUG, NAME) == AT


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_a_prompt_he_did_not_type_keeps_no_time(rig: SimpleNamespace) -> None:
    typed_time: Any = import_module("scripts.swarm.typed_time")
    _types("<task-notification>done</task-notification>")
    assert typed_time.last(SLUG, NAME) is None


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_a_failed_heartbeat_names_its_session(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    hook_manager: Any = import_module("hooks.hook_manager")
    lines: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(hook_manager, "log", lambda message, payload: lines.append((message, payload)))
    rig.server.connected = False
    hook_manager._swarm_heartbeat("working", payload={"session_id": "s1"})
    ((message, payload),) = lines
    assert (message, payload["agent"], payload["session_id"]) == ("swarm heartbeat failed", NAME, "s1")


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_a_time_the_store_keeps_refusing_names_whom_he_typed_to(rig: SimpleNamespace) -> None:
    exceptions: Any = import_module("redis.exceptions")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    rig.server.connected = False
    _types("where are we?")
    rig.server.connected = True

    def refuse(*command: Any) -> None:
        if str(command[0]).upper() == "SET":
            raise exceptions.NoPermissionError("write refused")

    rig.server.on_command = refuse
    with pytest.raises(exceptions.NoPermissionError) as refused:
        typed_time.resend(rig.redis)
    assert refused.value.__notes__ == [f"the time the operator typed to {NAME} is not in the store"]


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_keep_going_lifts_the_context_limit_and_restarts_the_300_seconds(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    hook_manager: Any = import_module("hooks.hook_manager")
    keep_going: Any = import_module("hooks.context.keep_going")
    idle: Any = import_module("scripts.swarm.idle")
    idle.prompted(rig.redis, SLUG, NAME, AT - 299_000)
    monkeypatch.setattr("hooks.context.master_coding.is_master", lambda _session: True)
    monkeypatch.setattr("hooks.common.inject_context", Mock())
    monkeypatch.setattr(hook_manager, "_prompt_secrets", Mock())
    monkeypatch.setattr(hook_manager, "_operator_words", Mock(return_value=True))
    monkeypatch.setattr(hook_manager.master_checkpoints, "prompt", Mock())
    hook_manager._prompt_steps(Mock(), {"session_id": "s1", "prompt": "keep going"}, "s1")
    hook_manager._swarm_heartbeat("working", "keep going")
    hook_manager._swarm_heartbeat("idle", payload={"session_id": "s1"})
    assert keep_going.held("s1")
    assert _held(rig, AT + 299_999)
    assert not _held(rig, AT + 300_000)
    assert keep_going.held("s1")
