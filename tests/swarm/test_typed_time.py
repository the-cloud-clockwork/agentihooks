"""The time the operator typed is kept on the master's machine first and reaches the store once the store takes it."""

import subprocess
from collections.abc import Callable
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
    assert _held(rig, AT + 339_999)
    assert not _held(rig, AT + 340_000)


@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_a_message_typed_with_remote_control_holds_five_minutes_on_every_machine(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook_manager: Any = import_module("hooks.hook_manager")
    command = ["sh", "-c", "read -r line", "claude", "--remote-control", "master 1"]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as running:
        monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: running.pid)
        _types("where are we?")
        hook_manager._swarm_heartbeat("idle", payload={})
        running.kill()
    assert _held(rig, AT + 299_999)
    assert not _held(rig, AT + 301_000)
    rig.elsewhere()
    assert _held(rig, AT + 299_999)
    assert not _held(rig, AT + 301_000)


@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_one_prompt_has_one_time_however_long_its_hook_runs(rig: SimpleNamespace) -> None:
    hook_manager: Any = import_module("hooks.hook_manager")
    idle: Any = import_module("scripts.swarm.idle")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    his = hook_manager._keep_typed_time({"prompt": "handoff now"})
    rig.clock.ms = AT + 3_000
    hook_manager._swarm_heartbeat("working", "handoff now", None, "", his)
    assert (typed_time.last(SLUG, NAME), idle.last_prompt(rig.redis, SLUG, NAME)) == (AT, AT)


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


@pytest.mark.feature("master-login-clock-waits-in-use")
def test_his_words_in_a_session_of_no_swarm_keep_the_time_he_last_typed_anywhere(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    words: Any = import_module("hooks.context.operator_words")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME")
    assert typed_time.last_any() is None
    assert not words.typed(
        {"session_id": "own", "prompt": "<task-notification>done</task-notification>"}, now=AT / 1000
    )
    assert typed_time.last_any() is None
    assert words.typed({"session_id": "own", "prompt": "where are we?"}, now=AT / 1000)
    assert typed_time.last_any() == AT


@pytest.mark.feature("master-login-clock-waits-in-use")
def test_a_disk_that_takes_no_time_never_loses_his_words(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    words: Any = import_module("hooks.context.operator_words")

    def full(at: int) -> None:
        raise OSError("no space left")

    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME")
    monkeypatch.setattr("scripts.swarm.typed_time.keep_any", full)
    assert words.typed({"session_id": "own", "prompt": "where are we?"})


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
    errors: Any = import_module("scripts.storage.errors")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    rig.server.connected = False
    _types("where are we?")
    rig.server.connected = True

    def refuse(*command: Any) -> None:
        if str(command[0]).upper() == "SET":
            raise errors.NotPermitted("write refused")

    rig.server.on_command = refuse
    with pytest.raises(errors.NotPermitted) as refused:
        typed_time.resend(rig.redis)
    assert refused.value.__notes__ == [f"the time the operator typed to {NAME} is not in the store"]


def _refuse_prompts_of(rig: SimpleNamespace, name: str) -> None:
    errors: Any = import_module("scripts.storage.errors")

    def refuse(*command: Any) -> None:
        if str(command[0]).upper() == "SET" and f"prompt:{name}" in str(command[1]):
            raise errors.NotPermitted("write refused")

    rig.server.on_command = refuse


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_a_refused_time_never_keeps_back_the_end_of_the_answer(rig: SimpleNamespace) -> None:
    hook_manager: Any = import_module("hooks.hook_manager")
    idle: Any = import_module("scripts.swarm.idle")
    _refuse_prompts_of(rig, NAME)
    _types("where are we?")
    rig.clock.ms = AT + 20_000
    hook_manager._swarm_heartbeat("idle", payload={})
    assert idle.last_answer(rig.redis, SLUG, NAME) == AT + 20_000


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_one_refused_time_never_keeps_back_another_agents(rig: SimpleNamespace) -> None:
    errors: Any = import_module("scripts.storage.errors")
    idle: Any = import_module("scripts.swarm.idle")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    other = "master@abcdef-0002"
    typed_time.keep(SLUG, NAME, AT)
    typed_time.keep(SLUG, other, AT)
    _refuse_prompts_of(rig, NAME)
    with pytest.raises(errors.NotPermitted):
        typed_time.resend(rig.redis)
    assert idle.last_prompt(rig.redis, SLUG, other) == AT


@pytest.mark.feature("operator-typed-time-survives-store-loss")
@pytest.mark.parametrize(
    ("module", "kind"),
    [
        ("scripts.swarm.store", "IdentityConflict"),
        ("scripts.inbox.seats", "SeatError"),
        ("scripts.events.bus", "StateConflict"),
        ("scripts.events.bus", "StateRefused"),
        ("scripts.storage.errors", "Changed"),
    ],
)
def test_a_master_the_records_refuse_never_keeps_back_a_later_one(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], module: str, kind: str
) -> None:
    failures: Any = import_module("scripts.hive.daemon_failures")
    idle: Any = import_module("scripts.swarm.idle")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    refusal = getattr(import_module(module), kind)
    later = "master@abcdef-0002"
    typed_time.keep_word(SLUG, NAME, (AT, idle.KEEP))
    typed_time.keep(SLUG, NAME, AT)
    typed_time.keep(SLUG, later, AT)

    def refuse(_store: object, _slug: str, name: str, _now_ms: int) -> None:
        raise refusal(f"stale identity of {name}")

    writes = failures.WriteFailures()
    with monkeypatch.context() as refused:
        refused.setattr("scripts.swarm.operator_grace.take_back", refuse)
        assert writes.step("typed time", lambda: typed_time.resend(rig.redis)) is False
    assert (writes.transport, writes.active["typed time"]["count"]) == (None, 1)
    assert [idle.last_prompt(rig.redis, SLUG, name) for name in (NAME, later)] == [None, AT]
    logged = capsys.readouterr().err.splitlines()[0]
    assert NAME in logged and f"{kind}: stale identity of {NAME}" in logged
    assert writes.step("typed time", lambda: typed_time.resend(rig.redis)) is True
    assert idle.last_prompt(rig.redis, SLUG, NAME) == AT


@pytest.mark.feature("operator-typed-time-survives-store-loss")
@pytest.mark.parametrize("kind", ["StoreGone", "StoreSilent"])
def test_a_store_that_does_not_answer_is_asked_for_one_master_only(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    errors: Any = import_module("scripts.storage.errors")
    failures: Any = import_module("scripts.hive.daemon_failures")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    asked: list[str] = []

    def silent(_redis: object, _slug: str, name: str, _at: int) -> None:
        asked.append(name)
        raise getattr(errors, kind)("no answer")

    monkeypatch.setattr("scripts.swarm.idle.prompted", silent)
    typed_time.keep(SLUG, NAME, AT)
    typed_time.keep(SLUG, "master@abcdef-0002", AT)
    writes = failures.WriteFailures()
    assert writes.step("typed time", lambda: typed_time.resend(rig.redis)) is False
    assert asked == [NAME]
    assert isinstance(writes.transport, getattr(errors, kind))


def _full_disk(patch: pytest.MonkeyPatch, _typed: Path) -> None:
    ledger_files: Any = import_module("scripts.swarm_ledger.ledger_files")
    write = ledger_files.atomic_write

    def full(path: Path, text: str) -> None:
        if path.name.startswith(NAME):
            raise OSError(28, "No space left on device")
        write(path, text)

    patch.setattr(ledger_files, "atomic_write", full)


def _unread_pane(patch: pytest.MonkeyPatch, typed: Path) -> None:
    import os

    def broken(*_arguments: object) -> bool:
        raise PermissionError(13, "Permission denied")

    typed.with_name(f"{NAME}.pane").write_text(f'[{os.getpid()}, "w1:p1", ""]')
    patch.setattr("scripts.swarm.unsent.stands", broken)


def _unreadable_word(_patch: pytest.MonkeyPatch, typed: Path) -> None:
    typed.with_name(f"{NAME}.word").write_bytes(b"\xff")


@pytest.mark.feature("operator-typed-time-survives-store-loss")
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (_full_disk, "No space left on device"),
        (_unread_pane, "Permission denied"),
        (_unreadable_word, "UnicodeDecodeError"),
    ],
)
def test_a_local_file_error_of_one_master_ends_neither_the_step_nor_the_hive(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fault: Callable[[pytest.MonkeyPatch, Path], None],
    reason: str,
) -> None:
    config: Any = import_module("hooks.config")
    failures: Any = import_module("scripts.hive.daemon_failures")
    idle: Any = import_module("scripts.swarm.idle")
    typed_time: Any = import_module("scripts.swarm.typed_time")
    later = "master@abcdef-0002"
    typed_time.keep(SLUG, NAME, AT)
    typed_time.keep(SLUG, later, AT)
    fault(monkeypatch, Path(config.AGENTIHOOKS_HOME) / "swarm" / SLUG / "typed" / f"{NAME}.typed")
    writes = failures.WriteFailures()
    assert writes.step("typed time", lambda: typed_time.resend(rig.redis)) is False
    assert writes.transport is None
    assert [idle.last_prompt(rig.redis, SLUG, name) for name in (NAME, later)] == [AT, AT]
    logged = capsys.readouterr().err.splitlines()[0]
    assert NAME in logged and reason in logged


@pytest.mark.feature("operator-typed-time-survives-store-loss")
@pytest.mark.parametrize("kind", [ConnectionResetError, TimeoutError])
def test_a_lost_connection_is_no_local_file_error(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: type[OSError]
) -> None:
    typed_time: Any = import_module("scripts.swarm.typed_time")
    asked: list[str] = []

    def lost(_redis: object, _slug: str, name: str, _at: int) -> None:
        asked.append(name)
        raise kind("no answer")

    monkeypatch.setattr("scripts.swarm.idle.prompted", lost)
    typed_time.keep(SLUG, NAME, AT)
    typed_time.keep(SLUG, "master@abcdef-0002", AT)
    with pytest.raises(kind):
        typed_time.resend(rig.redis)
    assert asked == [NAME]


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_a_file_that_cannot_be_written_still_leaves_the_time_in_the_store(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    idle: Any = import_module("scripts.swarm.idle")
    typed_time: Any = import_module("scripts.swarm.typed_time")

    def full(*_arguments: object) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(typed_time, "_write", full)
    _types("where are we?")
    assert idle.last_prompt(rig.redis, SLUG, NAME) == AT


@pytest.mark.feature("operator-typed-time-survives-store-loss")
def test_an_idle_beat_from_before_his_message_is_no_answer_to_it(rig: SimpleNamespace) -> None:
    idle: Any = import_module("scripts.swarm.idle")
    idle.beat(rig.redis, SLUG, NAME, idle.IDLE, AT - 5_000)
    idle.prompted(rig.redis, SLUG, NAME, AT)
    assert _held(rig, AT + 400_000)
    idle.answered(rig.redis, SLUG, NAME, AT + 400_000)
    assert _held(rig, AT + 699_999)
    assert not _held(rig, AT + 700_000)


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


def _writes(monkeypatch: pytest.MonkeyPatch, pid: int, line: str = "Keep going") -> None:
    """The operator writes into the pane of the master, whose session runs as ``pid``, and sends nothing."""
    import subprocess

    rule = "─" * 40
    done = subprocess.CompletedProcess([], 0, f"{rule}\n❯ {line}\n{rule}\n", "")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    monkeypatch.setattr("scripts.herdr_host.binary", lambda: "/bin/herdr")
    monkeypatch.setattr("hooks.context.account_sessions.agent_pid", lambda: pid)
    monkeypatch.setattr(subprocess, "run", lambda argv, **_options: done)
    hook_manager: Any = import_module("hooks.hook_manager")
    hook_manager._swarm_heartbeat("idle", payload={})


@pytest.mark.feature("master-unsent-text-holds")
def test_the_hive_tells_a_tick_on_another_machine_of_his_unsent_text(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    typed_time: Any = import_module("scripts.swarm.typed_time")
    _writes(monkeypatch, os.getpid())
    typed_time.resend(rig.redis)
    rig.elsewhere()
    assert _held(rig, AT + 299_999)
    assert not _held(rig, AT + 300_000)


@pytest.mark.feature("master-unsent-text-holds")
def test_the_hive_tells_a_tick_on_another_machine_when_his_unsent_text_went_away(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    typed_time: Any = import_module("scripts.swarm.typed_time")
    _writes(monkeypatch, os.getpid())
    typed_time.resend(rig.redis)
    _writes(monkeypatch, os.getpid(), "")
    for later in (39_000, 54_000):
        rig.clock.ms = AT + later
        typed_time.resend(rig.redis)
    rig.elsewhere()
    assert _held(rig, AT + 338_999)
    assert not _held(rig, AT + 339_000)


@pytest.mark.feature("master-unsent-text-holds")
def test_a_full_disk_at_the_look_that_finds_his_text_gone_only_moves_the_start_to_the_next_look(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    errors: Any = import_module("scripts.storage.errors")
    typed_time: Any = import_module("scripts.swarm.typed_time")

    def full(*_arguments: object) -> None:
        raise OSError("no space left on device")

    _writes(monkeypatch, os.getpid())
    typed_time.resend(rig.redis)
    _writes(monkeypatch, os.getpid(), "")
    rig.clock.ms = AT + 39_000
    with monkeypatch.context() as patch:
        patch.setattr(typed_time, "_write", full)
        with pytest.raises(errors.StoreRefused):
            typed_time.resend(rig.redis)
    rig.clock.ms = AT + 54_000
    typed_time.resend(rig.redis)
    rig.elsewhere()
    assert _held(rig, AT + 353_999)
    assert not _held(rig, AT + 354_000)


@pytest.mark.feature("master-unsent-text-holds")
def test_the_hive_tells_nothing_of_a_master_whose_process_ended(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    ended = subprocess.Popen(["true"])
    ended.wait()
    typed_time: Any = import_module("scripts.swarm.typed_time")
    _writes(monkeypatch, ended.pid)
    typed_time.resend(rig.redis)
    assert not _held(rig, AT + 1)
