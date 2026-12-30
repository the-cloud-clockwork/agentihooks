import json
from typing import Any

import pytest

from scripts.gates import progress

SLUG, ME = "hookprogress-2026-01-01", "engineer@abcdef-0001"


@pytest.fixture
def hook(tmp_path, monkeypatch):
    from scripts.swarm_ledger import ledger_hook
    from tests.store_double import StoreDouble

    marks = progress.Progress(StoreDouble(), SLUG)
    state = {"_meta": {"members": {ME: {"role": "member", "handled_rev": 0}}, "events": []}, "tasks": []}
    session = ledger_hook.new_session(SLUG, ME, "member")
    monkeypatch.setattr(ledger_hook, "SESSIONS", tmp_path)
    monkeypatch.setattr(ledger_hook, "progress_of", lambda bound: marks if bound is session else None)
    monkeypatch.setattr(ledger_hook, "first_shown", lambda session, owed: owed)
    sfile = tmp_path / "s.json"

    def call(command="ls", **extra):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, **extra}
        ledger_hook.on_tool(payload, session, state, sfile)

    call.marks, call.session, call.state, call.sfile, call.module = marks, session, state, sfile, ledger_hook
    return call


def spent(hook: Any) -> None:
    hook.session.update(blocks=2, bypass_posted=True)


def restarted(hook: Any) -> bool:
    return (hook.session["blocks"], hook.session["bypass_posted"]) == (0, False)


@pytest.mark.feature("no-forced-progress")
def test_a_push_records_the_outcome_and_restarts_the_stop_budget(hook: Any) -> None:
    spent(hook)
    hook("git push -u origin engineer-323133-0115")
    assert hook.marks.read(ME).outcome == "pushed"
    assert restarted(hook)


def test_an_opened_pull_request_is_an_outcome(hook):
    hook("gh pr create --base dev --title t --body b")
    assert hook.marks.read(ME).outcome == "pull request opened"


@pytest.mark.feature("no-forced-progress")
def test_tool_calls_without_progress_never_nudge_or_block_the_stop(
    hook: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_ledger import ledger_gate

    for _ in range(40):
        hook()
    assert capsys.readouterr().out == ""
    hook.module.on_stop({}, hook.session, hook.state, hook.sfile)
    assert capsys.readouterr().out == ""
    assert "calls" not in json.loads(hook.sfile.read_text())
    assert ledger_gate.DEFAULT_POLICY == {"stop_blocks": 3}
    assert not hasattr(hook.module, "outcome_seen")


@pytest.mark.feature("no-forced-progress")
def test_unhandled_operator_events_still_block_the_stop(
    hook: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("scripts.swarm_ledger.ledger_gate.unhandled_for", lambda *a: [{"rev": 1}])
    hook.module.on_stop({}, hook.session, hook.state, hook.sfile)
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "block"
    assert "1 operator event(s) are unhandled" in out["reason"]
    assert "tool calls" not in out["reason"]


@pytest.mark.feature("no-forced-progress")
def test_an_outcome_restarts_the_stop_budget(hook: Any) -> None:
    spent(hook)
    hook("git push")
    assert restarted(hook)


@pytest.mark.feature("no-forced-progress")
def test_a_ledger_write_restarts_the_stop_budget(hook: Any) -> None:
    spent(hook)
    hook(f"agentihooks ledger --slug {SLUG} --as {ME} comment phases/p1 done")
    assert restarted(hook)
    assert hook.marks.read(ME).outcome_at == 0


@pytest.mark.feature("stop-gate-ledger-variable")
@pytest.mark.parametrize(
    "command",
    [
        f"AH=agentihooks; $AH api --slug {SLUG} --as {ME} comment phases/p1 done",
        f'L="agentihooks api --slug {SLUG} --as {ME}"; $L comment phases/p1 done',
        f'AH=agentihooks && "${{AH}}" ledger --slug {SLUG} --as {ME} comment phases/p1 done',
        f'AH=agentihooks; "$AH" api --slug {SLUG} --as {ME} comment phases/p1 done',
    ],
)
def test_a_ledger_write_through_a_shell_variable_restarts_the_count(hook: Any, command: str) -> None:
    spent(hook)
    hook(command)
    assert restarted(hook)


@pytest.mark.feature("stop-gate-ledger-variable")
def test_a_ledger_write_through_an_environment_variable_restarts_the_count(
    hook: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEDGER_CLI", "agentihooks")
    spent(hook)
    hook(f"$LEDGER_CLI api --slug {SLUG} --as {ME} comment phases/p1 done")
    assert restarted(hook)


@pytest.mark.feature("stop-gate-ledger-variable")
def test_a_variable_naming_another_program_still_counts(hook: Any) -> None:
    spent(hook)
    hook(f"AH=echo; $AH api --slug {SLUG} --as {ME} comment phases/p1 done")
    assert not restarted(hook)


@pytest.mark.feature("stop-gate-ledger-variable")
def test_an_unset_variable_expands_to_nothing(hook: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UNSET_TAIL", raising=False)
    spent(hook)
    hook(f"AH=agentihooks; $AH$UNSET_TAIL api --slug {SLUG} --as {ME} comment phases/p1 done")
    assert restarted(hook)


@pytest.mark.feature("stop-gate-ledger-variable")
def test_an_assignment_built_from_another_variable_restarts_the_count(hook: Any) -> None:
    spent(hook)
    hook(f"BIN=/opt/venv/bin; AH=$BIN/agentihooks; $AH api --slug {SLUG} --as {ME} comment phases/p1 done")
    assert restarted(hook)


@pytest.mark.feature("stop-gate-ledger-variable")
def test_a_literal_write_counts_when_its_expansion_breaks_the_quoting(hook: Any) -> None:
    spent(hook)
    hook(f"""MSG="it's"; agentihooks api --slug {SLUG} --as {ME} comment phases/p1 $MSG""")
    assert restarted(hook)


@pytest.mark.feature("stop-gate-ledger-variable")
def test_an_unparsable_command_counts_as_a_plain_call(hook: Any) -> None:
    spent(hook)
    hook('echo "it')
    assert not restarted(hook)


@pytest.mark.feature("no-forced-progress")
def test_stop_holds_while_plan_mode_is_on(
    hook: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("scripts.swarm_ledger.ledger_gate.unhandled_for", lambda *a: [{"rev": 1}])
    hook.module.on_stop({"permission_mode": "plan"}, hook.session, hook.state, hook.sfile)
    assert capsys.readouterr().out == ""
    assert hook.session["blocks"] == 0
    hook.module.on_stop({"permission_mode": "default"}, hook.session, hook.state, hook.sfile)
    assert json.loads(capsys.readouterr().out)["decision"] == "block"


def test_a_failed_progress_signal_is_logged(hook: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = []

    def down(session):
        raise ConnectionError("refused")

    monkeypatch.setattr(hook.module, "progress_of", down)
    monkeypatch.setattr(hook.module, "log", lines.append)
    hook.module.note_outcome(hook.session, "pushed")
    assert lines == ["outcome not recorded: refused"]


def test_the_progress_signal_reads_the_sessions_swarm(monkeypatch):
    from scripts.swarm import store
    from scripts.swarm_ledger import ledger_hook

    client = object()
    monkeypatch.setattr(store, "redis_client", lambda: client)
    marks = ledger_hook.progress_of(ledger_hook.new_session(SLUG, ME, "member"))
    assert (marks.redis, marks.slug) == (client, SLUG)


@pytest.mark.feature("no-forced-progress")
@pytest.mark.parametrize("kind", ["checks", "reply", "task", None])
def test_a_live_declared_wait_restarts_the_stop_budget(
    hook: Any, monkeypatch: pytest.MonkeyPatch, kind: str | None
) -> None:
    from scripts.swarm import idle, store

    redis = hook.marks.redis
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    now = int(hook.module.time.time() * 1000)
    idle.declare_wait(redis, SLUG, ME, now + 60_000, "waiting for the declared target", now, on=kind)
    spent(hook)
    hook()
    assert restarted(hook)
    idle.end_wait(redis, SLUG, ME, now + 1)
    spent(hook)
    hook()
    assert not restarted(hook)


@pytest.mark.feature("no-forced-progress")
@pytest.mark.parametrize("until_offset", [-1, 0])
def test_an_expired_wait_keeps_the_stop_budget(hook: Any, monkeypatch: pytest.MonkeyPatch, until_offset: int) -> None:
    from scripts.swarm import idle, store

    redis = hook.marks.redis
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    now = 1_792_042_452_000
    monkeypatch.setattr(hook.module.time, "time", lambda: now / 1000)
    redis.set(idle.key(SLUG, "wait", ME), json.dumps({"until": now + until_offset, "on": "checks"}))
    spent(hook)
    hook()
    assert not restarted(hook)


@pytest.mark.feature("no-forced-progress")
@pytest.mark.parametrize("other_slug,other_name", [("another-swarm", ME), (SLUG, "another-agent")])
def test_another_agents_wait_keeps_the_stop_budget(
    hook: Any, monkeypatch: pytest.MonkeyPatch, other_slug: str, other_name: str
) -> None:
    from scripts.swarm import idle, store

    redis = hook.marks.redis
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    now = int(hook.module.time.time() * 1000)
    idle.declare_wait(redis, other_slug, other_name, now + 60_000, "awaiting checks", now, on="checks")
    spent(hook)
    hook()
    assert not restarted(hook)


@pytest.mark.feature("no-forced-progress")
def test_a_wait_one_millisecond_in_the_future_still_holds(hook: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import idle, store

    redis = hook.marks.redis
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    now = 1_792_042_452_000
    monkeypatch.setattr(hook.module.time, "time", lambda: now / 1000)
    redis.set(idle.key(SLUG, "wait", ME), json.dumps({"until": now + 1, "on": "checks"}))
    spent(hook)
    hook()
    assert restarted(hook)


@pytest.mark.feature("no-forced-progress")
@pytest.mark.parametrize("raw", ["not-json", "{}", '{"on": "checks"}'])
def test_an_unreadable_or_incomplete_wait_keeps_the_stop_budget(
    hook: Any, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    from scripts.swarm import idle, store

    redis = hook.marks.redis
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    messages = []
    monkeypatch.setattr(hook.module, "log", messages.append)
    redis.set(idle.key(SLUG, "wait", ME), raw)
    spent(hook)
    hook()
    assert not restarted(hook)
    if raw == "not-json":
        assert messages[0] == "wait unreadable: Expecting value: line 1 column 1 (char 0)"
