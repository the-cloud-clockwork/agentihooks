"""The host through the hook dispatch: events, state, cadence, compaction, blocks and their size."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import state_file
from hooks.connectors import channels, discovery, host, lifecycle
from hooks.connectors.attempt import Outcome
from hooks.connectors.contract import Block, Event
from hooks.context import broadcast
from hooks.context.injection_budget import KINDS, fit
from hooks.targets import emitter
from scripts.inbox import channel_send, cli
from scripts.inbox.store import InboxStore
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


def _told() -> list[tuple[str, str]]:
    return [(kind, text.removeprefix("=== CONTEXT INJECTION ===\n")) for kind, text in emitter.drain_blocks()]


@pytest.mark.feature("connector-session-state")
def test_every_twenty_refreshes_at_twenty_and_forty_then_forty_one_after_compact(home: Homes, install: Install) -> None:
    fake = Fake(every=20)
    install(fake=fake)
    caller = host.Caller(home({"fake": {}}), "one", "/w", "codex")
    host.begin(caller)
    refreshed = []
    for number in range(1, 41):
        names = host.due(caller)
        if names:
            host.ask(caller, "refresh", names)
            refreshed.append(number)
    assert refreshed == [20, 40]
    host.compact(caller)
    assert host.due(caller) == ["fake"]
    host.ask(caller, "refresh", ["fake"])
    assert fake.asked() == ["refresh", "refresh", "compact", "refresh"]


@pytest.mark.feature("connector-blocks")
def test_max_chars_clamps_all_direct_blocks_and_kinds_follow_brain(home: Homes, install: Install) -> None:
    install(fake=Fake(says={"start": [Block("é" * 100), Block("second")]}))
    caller = host.Caller(home({"fake": {"max_chars": 80, "max_bytes": 1000}}), "one", "/w", "codex")
    said = host.ask(caller, "start", ["fake"])
    assert said.texts
    assert sum(len(text) for _, text in said.texts) <= 80
    assert said.texts[0][1].endswith(host.CUT)
    assert KINDS.index("connector") == KINDS.index("brain") + 1
    assert fit(said.texts, 1000) == "\n".join(text for _, text in said.texts)


@pytest.fixture
def codex(home: Homes, install: Install) -> Callable[..., Fake]:
    """A fake connector on a harness whose context is buffered, so a test reads what each hook says."""

    def on(fake: Fake, **setting: int) -> Fake:
        install(fake=fake)
        home({"fake": setting}, target="codex")
        return fake

    return on


@pytest.mark.feature("connector-session-state")
def test_each_session_counts_its_own_tool_calls_and_keeps_its_own_state(codex: Callable[..., Fake]) -> None:
    def count(event: Event) -> list[Block]:
        event.state["seen"] = event.state.get("seen", 0) + 1
        return [Block(f"{event.session} {event.state['seen']}")]

    codex(Fake(every=2, does={"refresh": count}))
    for session in ("one", "two"):
        lifecycle.start(session, "/w")
    said = [lifecycle.tool_call({}, session) for session in ("one", "one", "two", "one", "one", "two")]
    assert said == [
        [],
        [("connector", "=== CONNECTOR: fake ===\none 1")],
        [],
        [],
        [("connector", "=== CONNECTOR: fake ===\none 2")],
        [("connector", "=== CONNECTOR: fake ===\ntwo 1")],
    ]


@pytest.mark.feature("connector-session-state")
def test_a_helper_counts_apart_from_its_session(codex: Callable[..., Fake]) -> None:
    fake = codex(Fake(every=2))
    lifecycle.tool_call({}, "one")
    lifecycle.tool_call({"agent_id": "helper"}, "one")
    assert fake.asked() == []
    lifecycle.tool_call({"agent_id": "helper"}, "one")
    assert [(event.name, event.session) for event in fake.events] == [("refresh", "helper")]


@pytest.mark.feature("connector-session-state")
def test_a_profile_sets_the_cadence_and_zero_means_never(codex: Callable[..., Fake]) -> None:
    fake = codex(Fake(every=1), every=0)
    lifecycle.start("one", "/w")
    lifecycle.compact("one", "/w")
    for _ in range(4):
        lifecycle.tool_call({}, "one")
    assert fake.asked() == ["start", "compact"]


@pytest.mark.feature("connector-session-state")
def test_a_compaction_makes_the_next_tool_call_a_refresh_for_that_session_alone(codex: Callable[..., Fake]) -> None:
    fake = codex(Fake(every=3, does={"compact": lambda event: event.state.clear()}))
    fake.does["start"] = lambda event: event.state.update(kept=1) or []
    for session in ("one", "two"):
        lifecycle.start(session, "/w")
    lifecycle.compact("one", "/w")
    for session in ("one", "two", "one", "one"):
        lifecycle.tool_call({}, session)
    assert fake.asked("one") == ["start", "compact", "refresh"]
    assert fake.events[-1].state == {}
    assert fake.asked("two") == ["start"]


@pytest.mark.feature("connector-session-state")
def test_the_end_of_a_session_removes_what_it_kept(codex: Callable[..., Fake]) -> None:
    codex(Fake())
    lifecycle.start("one", "/w")
    lifecycle.start("two", "/w")
    lifecycle.end("one")
    assert [bool(state_file.read(host.KEPT, session, host.KEPT_S)) for session in ("one", "two")] == [False, True]


@pytest.mark.feature("connector-blocks")
def test_direct_blocks_reach_the_session_and_a_severe_one_goes_with_the_alerts(codex: Callable[..., Fake]) -> None:
    fake = codex(Fake(says={"start": [Block("calm", title="News")], "prompt": [Block("loud", severity="critical")]}))
    lifecycle.start("one", "/w")
    lifecycle.prompt({"prompt": "do it", "cwd": "/w"}, "one")
    assert _told() == [
        ("connector", "=== CONNECTOR: fake ===\n[News]\ncalm"),
        ("alert", "=== CONNECTOR: fake ===\nloud"),
    ]
    assert [(event.prompt, event.cwd, event.target) for event in fake.events] == [
        ("", "/w", "codex"),
        ("do it", "/w", "codex"),
    ]


@pytest.mark.feature("connector-blocks")
def test_the_blocks_of_one_event_share_the_size_its_profile_allows(codex: Callable[..., Fake]) -> None:
    blocks = [Block("é" * 40), Block("b" * 200), Block("c" * 50)]
    codex(Fake(says={"start": blocks}), max_bytes=200)
    lifecycle.start("one", "/w")
    texts = [text for _, text in _told()]
    assert texts[0] == "=== CONNECTOR: fake ===\n" + "é" * 40
    assert texts[1].endswith(host.CUT)
    assert len(texts) == 2
    assert sum(len(text.encode()) for text in texts) <= 200


@pytest.mark.feature("emit-through-inbox")
def test_channel_brain_reconciles_and_is_delivered_via_inbox(
    home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = InboxStore(StoreDouble())
    monkeypatch.setattr(cli, "connected", lambda _operation: store)
    monkeypatch.setattr(
        channel_send, "receivers", lambda channel, _sender: (["reader"] if channel == "brain" else [], ())
    )
    fake = Fake(says={"start": [Block("feed", channel="brain")], "refresh": [Block("changed", channel="brain")]})
    install(loud=fake, good=Fake(says={"start": [Block("direct")]}))
    caller = host.Caller(home({"loud": {}, "good": {}}, target="codex"), "one", "/w", "codex")
    first = host.ask(caller, "start", ["loud", "good"])
    host.ask(caller, "start", ["loud"])
    assert first.texts == [("connector", "=== CONNECTOR: good ===\ndirect")]
    assert first.faults == {}
    assert [item.text for item in store.mailbox("reader")] == ["feed"]
    host.ask(caller, "refresh", ["loud"])
    assert [item.text for item in store.mailbox("reader")] == ["feed", "changed"]
    fake.says["refresh"] = []
    host.ask(caller, "refresh", ["loud"])
    items = store.mailbox("reader")
    assert len(items) == 3
    assert "withdrawn" in items[-1].text
    host.ask(caller, "refresh", ["loud"])
    assert len(store.mailbox("reader")) == 3
    assert not Path(broadcast.BROADCAST_FILE).exists()


@pytest.mark.feature("emit-through-inbox")
def test_channel_reconciliation_is_separate_for_connectors_and_reaches_new_subscribers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InboxStore(StoreDouble())
    readers = ["first"]
    monkeypatch.setattr(cli, "connected", lambda _operation: store)
    monkeypatch.setattr(channel_send, "receivers", lambda _channel, _sender: (readers, ()))
    blocks = [(Block("feed", channel="brain"), "feed")]
    channels.reconcile("one", "/home", blocks)
    channels.reconcile("two", "/home", blocks)
    readers.append("second")
    channels.reconcile("one", "/home", blocks)
    assert [item.text for item in store.mailbox("first")] == ["feed", "feed"]
    assert [item.text for item in store.mailbox("second")] == ["feed"]


@pytest.mark.feature("connector-session-state")
def test_cadence_can_refresh_only_after_compaction(home: Homes, install: Install) -> None:
    from hooks.connectors.contract import Cadence

    fake = Fake(every=0)
    setattr(fake, "cadence", lambda: Cadence(every=None, on_compact=True, max_chars=12000))
    install(fake=fake)
    caller = host.Caller(home({"fake": {}}), "one", "/w", "codex")
    host.begin(caller)
    assert all(host.due(caller) == [] for _ in range(40))
    host.compact(caller)
    assert host.due(caller) == ["fake"]
    assert host.due(caller) == []


@pytest.mark.feature("connector-session-state")
def test_a_failing_cadence_does_not_remove_a_healthy_connector(home: Homes, install: Install) -> None:
    from hooks.connectors.contract import Cadence

    faulty = Fake()
    setattr(faulty, "cadence", lambda: Cadence(every=1))
    install(faulty=faulty, healthy=Fake(every=1, says={"refresh": [Block("healthy")]}))
    caller = host.Caller(home({"faulty": {}, "healthy": {}}), "one", "/w", "codex")
    discovery.load("faulty")

    def fails() -> Cadence:
        raise RuntimeError("configuration unavailable")

    setattr(faulty, "cadence", fails)
    host.begin(caller)
    assert host.due(caller) == ["healthy"]
    host.compact(caller)
    assert host.due(caller) == ["healthy"]
    assert host.ask(caller, "refresh", ["faulty", "healthy"]).texts == [
        ("connector", "=== CONNECTOR: healthy ===\nhealthy")
    ]
    assert host.status(caller, "faulty")["fault"] == "cadence failed"


@pytest.mark.feature("connector-blocks")
def test_connector_character_limit_is_used_until_a_profile_overrides_it(home: Homes, install: Install) -> None:
    from hooks.connectors.contract import Cadence

    fake = Fake(says={"start": [Block("x" * 15000)]})
    setattr(fake, "cadence", lambda: Cadence(every=None, on_compact=True, max_chars=12000))
    install(fake=fake)
    root = home({"fake": {}})
    caller = host.Caller(root, "one", "/w", "codex")
    said = host.ask(caller, "start", ["fake"])
    assert sum(len(text) for _, text in said.texts) == 12000
    home({"fake": {"max_chars": 80}})
    assert sum(len(text) for _, text in host.ask(caller, "start", ["fake"]).texts) == 80


@pytest.mark.feature("connector-blocks")
def test_a_connector_that_fails_or_answers_badly_loses_only_its_own_text(
    home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_event: Event) -> Any:
        raise RuntimeError("no source")

    good = Fake(says={"start": [Block("good")]})
    install(failing=Fake(does={"start": fail}), wrong=Fake(does={"start": lambda _event: "text"}), good=good)
    home({"failing": {}, "wrong": {}, "missing": {}, "good": {}}, target="codex")
    lifecycle.start("one", "/w")
    assert _told() == [("connector", "=== CONNECTOR: good ===\ngood")]
    monkeypatch.setattr(host, "begin", Mock(side_effect=PermissionError("read only")))
    lifecycle.start("one", "/w")
    assert _told() == []


@pytest.mark.feature("connector-blocks")
def test_a_connector_that_hangs_delays_its_session_once_and_is_asked_again_later(
    codex: Callable[..., Fake], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(host, "time", Mock(time=lambda: now[0]))
    monkeypatch.setattr(host, "attempt", lambda step: Outcome(fault="no answer", hung=True) if step() else Outcome([]))
    fake = codex(Fake(says={"prompt": [Block("late")]}))
    for session, later in (("one", 0), ("one", 299), ("two", 0), ("one", 2)):
        now[0] += later
        lifecycle.prompt({}, session)
    assert [event.session for event in fake.events] == ["one", "two", "one"]
    assert _told() == []


def _dispatch(event: str, **payload: Any) -> None:
    from hooks.hook_manager import EVENT_HANDLERS

    EVENT_HANDLERS[event]({"hook_event_name": event, "session_id": "one", "cwd": "/w", **payload})


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The hook dispatch with its swarm and its background steps replaced."""
    from hooks import config, hook_manager

    monkeypatch.setattr("scripts.swarm.store.shared_client", Mock(return_value=None))
    for flag in ("BRAIN_ENABLED", "QUOTA_POLICY_ENABLED", "QUOTA_USAGE_INJECTION_ENABLED"):
        monkeypatch.setattr(config, flag, False)
    for step in (
        "_fresh_receipt",
        "_herdr_resume",
        "_hive_join",
        "_inject_refocus",
        "_link_codex_rollout",
        "_request_trace_flush",
        "_start_documentation_session",
        "_swarm_after_tool",
        "_swarm_heartbeat",
        "_swarm_ledger",
    ):
        monkeypatch.setattr(hook_manager, step, Mock())
    for step in ("_refocus_blocks", "_seat_inbox_blocks", "_wait_nudge_blocks"):
        monkeypatch.setattr(hook_manager, step, Mock(return_value=[]))
    monkeypatch.setattr("hooks.context.swarm_gates.pretool", Mock(return_value=None))
    monkeypatch.setattr("hooks.lifecycle.guard.pretool", Mock(return_value=None))
    monkeypatch.setattr("hooks.lifecycle.guard.session_event", Mock())
    monkeypatch.setattr("hooks.lifecycle.deps_kick.kick", Mock())
    monkeypatch.setattr("hooks.lifecycle.start_kicks.kick", Mock())
    monkeypatch.setattr("scripts.swarm.health.activity.record", Mock())
    return monkeypatch


@pytest.mark.feature("connector-hook-host-only")
@pytest.mark.feature("connector-blocks")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("enabled", [True, False])
def test_the_hooks_hand_every_event_of_a_session_to_its_connectors(
    target: str, enabled: bool, home: Homes, install: Install, quiet: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks import config

    quiet.setattr(config, "BRAIN_ENABLED", enabled)
    adapter_start = Mock()
    adapter_end = Mock()
    quiet.setattr("hooks.context.brain_adapter.inject_on_session_start", adapter_start)
    quiet.setattr("hooks.context.brain_adapter.clear_session_state", adapter_end)
    fake = Fake(every=1, says={name: [Block(f"text of {name}")] for name in ("start", "prompt", "refresh")})
    install(fake=fake)
    home({"fake": {}}, target=target)
    _dispatch("SessionStart", source="startup")
    _dispatch("SubagentStart", agent_id="helper")
    _dispatch("UserPromptSubmit", prompt="do it")
    call = {"tool_name": "Glob", "tool_input": {"pattern": "*"}, "tool_use_id": "1"}
    _dispatch("PreToolUse", **call)
    _dispatch("PostToolUse", **call, tool_response={"filenames": []})
    _dispatch("PreCompact")
    _dispatch("SessionEnd", reason="other")
    assert fake.asked("one") == ["start", "prompt", "refresh", "compact"]
    assert fake.asked("helper") == ["start"]
    told = capsys.readouterr().out + "\n".join(text for _, text in emitter.drain_blocks())
    assert [told.count(f"text of {name}") for name in ("start", "prompt", "refresh")] == [2, 1, 1]
    adapter_start.assert_not_called()
    adapter_end.assert_not_called()


@pytest.mark.feature("connector-hook-host-only")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("selection", ["absent", "missing", "failing"])
def test_a_connector_that_cannot_deliver_never_falls_back_to_the_adapter(
    target: str,
    selection: str,
    home: Homes,
    install: Install,
    quiet: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from hooks import config

    quiet.setattr(config, "BRAIN_ENABLED", True)
    adapter = Mock()
    quiet.setattr("hooks.context.brain_adapter.inject_on_session_start", adapter)
    failure = Mock(side_effect=RuntimeError("connector unavailable"))
    fake = Fake(does={"start": failure})
    install(fake=fake)
    selected = {} if selection == "absent" else {("fake" if selection == "failing" else "missing"): {}}
    home(selected, target=target)

    _dispatch("SessionStart", source="startup")
    _dispatch("SubagentStart", agent_id="helper")

    adapter.assert_not_called()
    assert fake.asked("one") == (["start"] if selection == "failing" else [])
    assert fake.asked("helper") == (["start"] if selection == "failing" else [])
    capsys.readouterr()
    emitter.drain_blocks()


@pytest.mark.feature("connector-blocks")
def test_a_home_that_names_no_connector_loads_none_and_keeps_no_file(
    home: Homes, install: Install, tmp_path: Path
) -> None:
    fake = Fake(says={"start": [Block("text")]})
    install(fake=fake)
    index = home() / "doctrine" / "index.json"
    for _ in range(2):
        lifecycle.start("one", "/w")
        assert lifecycle.tool_call({}, "one") == []
        lifecycle.compact("one", "/w")
        assert not lifecycle.active()
        index.write_text(json.dumps(["not a record"]))
    assert (fake.events, state_file.read(host.KEPT, "one", host.KEPT_S)) == ([], {})


@pytest.mark.feature("session-injection-measure")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("name", ["rules", "notes"])
@pytest.mark.parametrize("severe", [False, True])
def test_connector_banner_reaches_transcript_measurement(
    target: str,
    name: str,
    severe: bool,
    home: Homes,
    install: Install,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.profiles import render

    message = "--- Project rules ---\nread the current rules"
    block = Block(message, severity="critical" if severe else "info")
    install(**{name: Fake(says={"start": [block]})})
    home({name: {}}, target=target)
    lifecycle.start("one", "/w")
    content = capsys.readouterr().out + "\n".join(text for _, text in emitter.drain_blocks())
    assert f"=== CONNECTOR: {name} ===\n{message}" in content
    row = (
        {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": content}}
        if target == "claude"
        else {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": content}],
            },
        }
    )
    path = tmp_path / "one.jsonl"
    path.write_text(json.dumps(row))
    assert render.main(["injections", str(path), "--json"]) == 0
    session = json.loads(capsys.readouterr().out)["sessions"][0]
    assert session["groups"]["connector"] == len(content) - len("=== CONTEXT INJECTION ===\n")
    assert session["groups"]["connector"] > len(message)
    assert session["total"]["characters"] == len(content)
