from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import config, hook_manager
from hooks.context import context_recycle, context_usage, keep_going, swarm_heartbeat
from scripts.swarm.store import RedisStore, SwarmConfig

WORK = ("Bash", {"command": "git commit -m x"})


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    import fakeredis

    for module in (config, context_recycle, context_usage):
        monkeypatch.setattr(module, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(context_recycle, "COMPACT_LIMIT", 600)
    monkeypatch.setattr(context_recycle, "HANDOFF_MARGIN", 50)
    monkeypatch.setattr(context_recycle, "codex_context", lambda session_id: None)
    result = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    for slug, limit in (("low", 300), ("high", 800), ("none", 0)):
        result.create(SwarmConfig(slug, "/repo", max_eng=1, max_ci=0, compact_limit=limit))
    return result


def env(slug: str) -> dict[str, str]:
    return {"AGENTIHOOKS_AGENT_NAME": "master@a1b2c3-0001", "AGENTIHOOKS_SWARM": slug}


def size(thousands: int, session: str) -> None:
    window = {"context_window_size": 1_000_000, "used_percentage": thousands / 10}
    context_usage.record_context_usage(session, window)


def told(slug: str) -> str:
    return context_recycle.directive(slug, env(slug)) or ""


def refusal(slug: str) -> str:
    return context_recycle.gate(*WORK, slug, env(slug)) or ""


@pytest.mark.feature("swarm-compact-limit-per-swarm")
@pytest.mark.parametrize("slug,limit", [("low", 300), ("high", 800), ("none", 600)])
def test_each_swarm_on_one_computer_is_held_to_its_own_limit(store: RedisStore, slug: str, limit: int) -> None:
    size(limit - 1, slug)
    assert swarm_heartbeat.follow_limit(slug, env(slug), store.redis)
    assert told(slug) == ""
    size(limit, slug)
    assert f"before the {limit + 50}k hard gate" in told(slug)
    assert refusal(slug) == ""
    size(limit + 50, slug)
    assert f"{limit + 50}k limit" in told(slug)
    assert f"{limit + 50}k limit" in refusal(slug)


@pytest.mark.feature("swarm-compact-limit-per-swarm")
def test_a_changed_limit_reaches_a_running_session_and_tells_it_again(store: RedisStore) -> None:
    size(300, "low")
    swarm_heartbeat.follow_limit("low", env("low"), store.redis)
    assert "350k hard gate" in told("low")
    store.update("low", compact_limit=500)
    swarm_heartbeat.follow_limit("low", env("low"), store.redis)
    size(499, "low")
    assert told("low") == refusal("low") == ""
    size(500, "low")
    assert "550k hard gate" in told("low")
    swarm_heartbeat.follow_limit("low", env("low"), store.redis)
    assert told("low") == ""
    store.update("low", compact_limit=0)
    swarm_heartbeat.follow_limit("low", env("low"), store.redis)
    size(600, "low")
    assert "650k hard gate" in told("low")


def test_a_swarm_without_a_limit_does_not_repeat_what_the_session_was_told(store: RedisStore) -> None:
    size(600, "none")
    assert "HANDOFF PREPARATION" in told("none")
    swarm_heartbeat.follow_limit("none", env("none"), store.redis)
    assert told("none") == ""


def test_the_last_limit_read_holds_while_redis_is_gone(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    size(100, "low")
    swarm_heartbeat.follow_limit("low", env("low"), store.redis)
    monkeypatch.setattr("scripts.swarm.hook_redis.client", Mock(side_effect=ConnectionError("gone")))
    with pytest.raises(ConnectionError):
        swarm_heartbeat.follow_limit("low", env("low"))
    size(350, "low")
    assert "350k limit" in refusal("low")
    size(650, "high")
    assert "650k limit" in refusal("high")


def test_a_quick_or_removed_swarm_keeps_its_limit_and_raises_nothing(store: RedisStore) -> None:
    size(650, "gone")
    assert not swarm_heartbeat.follow_limit("gone", env("gone"), store.redis)
    assert "650k limit" in refusal("gone")


@pytest.mark.feature("swarm-compact-limit-per-swarm")
def test_a_blocked_master_may_only_raise_the_limit_of_its_own_swarm_back(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "low")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    size(400, "low")
    swarm_heartbeat.follow_limit("low", env("low"), store.redis)

    def passes(command: str) -> bool:
        return context_recycle.gate("Bash", {"command": command}, "low", env("low")) is None

    assert "`agentihooks swarm low set compact-limit=600`" in refusal("low")
    for value in ("301", "600", "0"):
        assert passes(f"agentihooks swarm low set compact-limit={value}")
    for command in (
        "agentihooks swarm low set compact-limit=300",
        "agentihooks swarm low set compact-limit=200",
        "agentihooks swarm low set compact-limit=601",
        "agentihooks swarm low set compact-limit=high",
        "agentihooks swarm low set max-agents=600",
        "agentihooks swarm low set compact-limit=600 max-agents=9",
        "agentihooks swarm high set compact-limit=600",
        "agentihooks swarm low set compact-limit=600 && git push",
        "other swarm low set compact-limit=600",
    ):
        assert not passes(command), command
    store.update("low", compact_limit=600)
    swarm_heartbeat.follow_limit("low", env("low"), store.redis)
    assert refusal("low") == ""


def test_at_the_usual_limit_a_blocked_master_cannot_raise_it_and_no_other_seat_ever_can(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = {"command": "agentihooks swarm {} set compact-limit={}"}
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "none")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    size(650, "none")
    swarm_heartbeat.follow_limit("none", env("none"), store.redis)
    for value in (0, 600, 900):
        raised = {"command": command["command"].format("none", value)}
        assert "BLOCKED" in (context_recycle.gate("Bash", raised, "none", env("none")) or "")
    assert "set too low" not in refusal("none")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "low")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t1")
    size(400, "low")
    swarm_heartbeat.follow_limit("low", env("low"), store.redis)
    raised = {"command": command["command"].format("low", 600)}
    assert "BLOCKED" in (context_recycle.gate("Bash", raised, "low", env("low")) or "")
    assert "set too low" not in refusal("low")


def test_a_session_of_no_swarm_reads_no_setting(store: RedisStore) -> None:
    size(700, "alone")
    assert not swarm_heartbeat.follow_limit("alone", {}, Mock(side_effect=AssertionError))
    assert not swarm_heartbeat.follow_limit("", env("low"), Mock(side_effect=AssertionError))


@pytest.mark.feature("swarm-compact-limit-per-swarm")
def test_keep_going_lifts_one_session_of_a_swarm_with_its_own_limit(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "low")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    for session in ("low", "other"):
        size(400, session)
        swarm_heartbeat.follow_limit(session, env("low"), store.redis)
    keep_going.notice({"session_id": "low", "prompt": "keep going"}, True)
    assert refusal("low") == ""
    assert "350k limit" in (context_recycle.gate(*WORK, "other", env("low")) or "")


@pytest.mark.feature("swarm-compact-limit-per-swarm")
def test_every_tool_call_brings_the_limit_in_line(monkeypatch: pytest.MonkeyPatch) -> None:
    followed = Mock()
    monkeypatch.setattr("scripts.swarm.safety_nudge.record", Mock())
    for name in ("beat", "report"):
        monkeypatch.setattr(swarm_heartbeat, name, Mock())
    monkeypatch.setattr(swarm_heartbeat, "follow_limit", followed)
    hook_manager._swarm_heartbeat("working", payload={"session_id": "s1", "agent_id": "child"})
    followed.assert_called_once_with("s1")
