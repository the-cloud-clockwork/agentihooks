"""An expert started on an order of the operator is named on the order's time limit, before and after the deadline."""

import io
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from profiles.package.roles._guards import order_limit as guard
from scripts.swarm import checkpoints, expert_commands, expert_lineage, fresh_proof, hold_expiry, limits
from scripts.swarm.store import RedisStore
from tests.swarm.expert_fixture import MASTER, acting, mission_file, run, store
from tests.swarm.test_expert_mission import GOOD

pytestmark = pytest.mark.unit
_fixtures = mission_file, store
ORDER = "Finish the whole gdoc in the next 12 hours.\nFor tomorrow 9 am CET everything is merged to dev"
QUOTED = '"Why is it so difficult to keep a batch being built", 21 November, master pane.'
ON_ORDER = GOOD.replace(
    QUOTED,
    "Typed in the master pane:\n\n> Finish the whole gdoc in the next\n> 12 hours. For tomorrow 9 am CET\n"
    "> everything is merged to dev.",
)
HELD = "1224-202000"
SET = datetime(2026, 12, 24, 20, 20, tzinfo=UTC)
DUE = SET + timedelta(hours=12)
EARLY, LATE = SET + timedelta(hours=11, minutes=44), DUE + timedelta(minutes=3)


@pytest.fixture(autouse=True)
def master(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    monkeypatch.setattr(checkpoints, "SWARM_HOME", tmp_path / "swarm")
    monkeypatch.setattr(limits, "wake", lambda *_: None)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    acting(monkeypatch, MASTER)


def start(monkeypatch: pytest.MonkeyPatch, mission_file: Path, text: str, at: datetime) -> None:
    monkeypatch.setattr(expert_commands, "now_ms", lambda: int(at.timestamp() * 1000))
    mission_file.write_text(text)
    assert run("sw", "expert", "start", str(mission_file)) == 0


def names() -> list[tuple[str, str]]:
    return [(limit.who, limit.expert) for limit in limits.opened("sw")]


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize("at", [EARLY, LATE])
def test_an_expert_started_on_his_order_is_named_on_its_limit_early_or_late(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path, at: datetime
) -> None:
    held = limits.hold("sw", ORDER, DUE, SET)
    start(monkeypatch, mission_file, ON_ORDER, at)
    assert names() == [("expert-1", at.isoformat(timespec="seconds"))]
    late = DUE + timedelta(hours=20)
    assert limits.refusal("sw", late) == "" and limits.notices("sw", late) == []
    assert f"LATE, expert-1 is on it since {at:%Y-%m-%d %H:%M} UTC. His words: " in limits.status("sw", late)
    [kept] = limits.opened("sw")
    assert (kept.id, kept.words, kept.set_at, kept.due) == (held.id, held.words, held.set_at, held.due)


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize("words", ["", HELD])
def test_only_a_mission_that_quotes_his_words_or_names_the_limit_is_on_it(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path, words: str
) -> None:
    assert limits.hold("sw", ORDER, DUE, SET).id == HELD
    start(monkeypatch, mission_file, GOOD.replace(QUOTED, f"{QUOTED} {words}"), EARLY)
    assert names() == ([("expert-1", EARLY.isoformat(timespec="seconds"))] if words else [("", "")])
    assert bool(limits.refusal("sw", LATE)) is not bool(words)


@pytest.mark.feature("order-time-limits")
def test_an_expert_started_before_he_gave_the_order_is_not_on_it(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path
) -> None:
    limits.hold("sw", ORDER, DUE, SET)
    start(monkeypatch, mission_file, ON_ORDER, SET - timedelta(days=1))
    assert names() == [("", "")]


@pytest.mark.feature("order-time-limits")
def test_a_stopped_expert_leaves_the_limit_and_the_next_one_takes_it(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path
) -> None:
    limits.hold("sw", ORDER, DUE, SET)
    start(monkeypatch, mission_file, ON_ORDER, EARLY)
    start(monkeypatch, mission_file, GOOD, EARLY)
    assert run("sw", "expert", "stop", "expert-2", "--note", "another mission") == 0
    assert names()[0][0] == "expert-1" and limits.refusal("sw", LATE) == ""
    assert run("sw", "expert", "stop", "expert-1", "--note", "wrong mission") == 0
    assert names() == [("", "")] and limits.refusal("sw", LATE).startswith(limits.REFUSAL.format(slug="sw"))
    start(monkeypatch, mission_file, ON_ORDER, LATE)
    assert names()[0][0] == "expert-3"


@pytest.mark.feature("order-time-limits")
def test_the_status_names_the_running_expert_on_a_limit_marked_before_limits_kept_a_name(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    at = int(LATE.timestamp() * 1000)
    expert_lineage.start(store, "sw", GOOD, "/m/other.md", "xhigh", MASTER, at)
    expert_lineage.start(store, "sw", ON_ORDER, "/m/doc.md", "xhigh", MASTER, at)
    lost = expert_lineage.get(store, "sw", "expert-1").mission.rpartition("/")[2]
    store.redis.hdel(store.key("sw", "expert-missions"), lost)
    limits.hold("sw", ORDER, DUE, SET)
    marked = DUE + timedelta(minutes=2)
    assert limits.refusal("sw", marked, expert=True) == ""
    assert names() == [("", marked.isoformat(timespec="seconds"))]
    assert run("sw", "expert", "status") == 0
    assert "expert-2 running" in capsys.readouterr().out
    assert names() == [("expert-2", marked.isoformat(timespec="seconds"))]


@pytest.mark.feature("order-time-limits")
def test_an_expert_agent_whose_prompt_quotes_his_order_is_on_the_limit_before_the_deadline() -> None:
    now = datetime.now(UTC)
    limits.hold("sw", ORDER, now + timedelta(hours=1), now - timedelta(hours=1))

    def call(tool: str, **inputs: Any) -> str:
        return guard.deny_reason({"tool_name": tool, "tool_input": inputs, "session_id": "s"})

    assert call("Agent", name="scan-expert", prompt="another mission") == ""
    assert call("Bash", command=f"agentihooks swarm sw expert start m.md # {ORDER}") == ""
    assert call("Agent", name="builder", prompt=ORDER) == "" and names() == [("", "")]
    assert call("Agent", name="doc-expert", prompt=f"Your order: '{ORDER}'") == ""
    assert names()[0][0] == "doc-expert" and names()[0][1]


@pytest.mark.feature("order-time-limits")
@pytest.mark.parametrize(
    "name,who", [("--name doc-expert", "doc-expert"), ("--name='doc-expert'", "doc-expert"), ("", "")]
)
def test_an_expert_session_whose_command_quotes_his_order_is_on_the_limit_before_the_deadline(
    name: str, who: str
) -> None:
    now = datetime.now(UTC)
    limits.hold("sw", ORDER, now + timedelta(hours=1), now - timedelta(hours=1))
    command = f"agentihooks init-agent {name} --profile expert --prompt '{ORDER}'"
    assert guard.deny_reason({"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s"}) == ""
    [(found, since)] = names()
    assert found == who and since


@pytest.mark.feature("order-time-limits")
def test_an_expert_start_succeeds_and_says_so_when_the_limits_cannot_be_saved(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    limits.hold("sw", ORDER, DUE, SET)
    with patch.object(limits, "save", side_effect=OSError("disk full")):
        start(monkeypatch, mission_file, ON_ORDER, EARLY)
    told = expert_commands.UNNAMED.format(lineage="expert-1", slug="sw", error="disk full")
    assert told in capsys.readouterr().err and names() == [("", "")]


@pytest.mark.feature("order-time-limits")
def test_the_fresh_check_fails_once_a_limit_names_no_expert_or_any_expert_counts() -> None:
    check = fresh_proof.CHECKS["limit-names-its-expert"]
    assert check()
    with patch.object(limits, "staff", return_value=None):
        assert not check()
    with patch.object(limits, "quotes", return_value=True):
        assert not check()
    with patch.object(limits, "leave", return_value=None):
        assert not check()


@pytest.mark.feature("order-time-limits")
def test_another_mission_never_opens_the_swarm_builders(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path, store: RedisStore
) -> None:
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    store.update("sw", gates={"order-expert": "enforce"})
    limits.hold("sw", ORDER, DUE, SET)
    assert (
        guard.deny_reason({"tool_name": "Bash", "tool_input": {"command": "agentihooks swarm sw expert start m.md"}})
        == ""
    )
    start(monkeypatch, mission_file, GOOD, EARLY)
    reason = guard.deny_reason({"tool_name": "Agent", "tool_input": {"name": "builder"}})
    assert ORDER in reason and HELD in reason
    assert names()[0][0] == ""


@pytest.mark.feature("order-time-limits")
def test_an_ended_named_expert_closes_builders_until_another_starts_on_the_order(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path, store: RedisStore
) -> None:
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    store.update("sw", gates={"order-expert": "enforce"})
    limits.hold("sw", ORDER, DUE, SET)
    start(monkeypatch, mission_file, ON_ORDER, EARLY)
    builder = {"tool_name": "Agent", "tool_input": {"name": "builder"}}
    assert guard.deny_reason(builder) == ""
    expert_lineage.stop(store, "sw", "expert-1", MASTER, "order work ended", int(LATE.timestamp() * 1000))
    assert names()[0][0] == "expert-1"
    assert ORDER in guard.deny_reason(builder)
    start(monkeypatch, mission_file, GOOD, LATE)
    assert ORDER in guard.deny_reason(builder)
    start(monkeypatch, mission_file, ON_ORDER, LATE)
    assert guard.deny_reason(builder) == ""
    assert names()[0][0] == "expert-3"


@pytest.mark.feature("order-time-limits")
def test_a_plain_expert_subagent_is_not_a_running_lineage(monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    store.update("sw", gates={"order-expert": "enforce"})
    limits.hold("sw", ORDER, DUE, SET)
    assert guard.deny_reason({"tool_name": "Agent", "tool_input": {"name": "doc-expert", "prompt": ORDER}}) == ""
    assert ORDER in guard.deny_reason({"tool_name": "Agent", "tool_input": {"name": "builder"}})


@pytest.mark.feature("order-time-limits")
def test_the_added_deadline_restriction_observes_before_the_master_switches_it(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    from scripts.gates import log

    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    limits.hold("sw", ORDER, DUE, SET)
    assert (
        guard.deny_reason({"tool_name": "Bash", "tool_input": {"command": "agentihooks swarm sw expert start m.md"}})
        == ""
    )
    assert guard.deny_reason({"tool_name": "Agent", "tool_input": {"name": "builder"}}) == ""
    rows = [row for row in log.recent("sw") if row["gate"] == "order-expert"]
    assert len(rows) == 1 and rows[0]["kind"] == "observe" and ORDER in rows[0]["reason"]
    store.update("sw", gates={"order-expert": "enforce"})
    assert ORDER in guard.deny_reason({"tool_name": "Agent", "tool_input": {"name": "builder"}})


@pytest.mark.feature("order-time-limits")
def test_the_added_deadline_restriction_ends_once_its_number_did_not_move(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path, store: RedisStore
) -> None:
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    store.update("sw", gates={"order-expert": "enforce"})
    limits.hold("sw", ORDER, DUE, SET)
    start(monkeypatch, mission_file, ON_ORDER, EARLY)
    expert_lineage.stop(store, "sw", "expert-1", MASTER, "order work ended", int(LATE.timestamp() * 1000))
    builder = {"tool_name": "Agent", "tool_input": {"name": "builder"}}
    assert ORDER in guard.deny_reason(builder)
    spec = {"order-expert": hold_expiry.HOLDS["order-expert"]}
    for now_ms in (hold_expiry.WINDOW_MS, 2 * hold_expiry.WINDOW_MS):
        hold_expiry.evaluate(store.redis, now_ms, lambda *_: 1.0, spec)
    assert guard.deny_reason(builder) == ""


@pytest.mark.feature("order-time-limits")
def test_a_deadline_store_failure_allows_builders_with_a_diagnostic(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    held = limits.hold("sw", ORDER, DUE, SET)
    limits.save("sw", replace(held, expert=EARLY.isoformat(), who="expert-1"))
    builder = {"tool_name": "Agent", "tool_input": {"name": "builder"}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(builder)))
    with patch("scripts.swarm.store.connect", side_effect=RuntimeError("test store unavailable")):
        assert guard.main() == 0
    assert "test store unavailable" in capsys.readouterr().out


@pytest.mark.feature("order-time-limits")
def test_future_and_commit_closed_limits_do_not_read_the_expert_store() -> None:
    now = datetime.now(UTC)
    limits.hold("sw", "future order", now + timedelta(hours=1), now)
    held = limits.hold("sw", ORDER, DUE, SET)
    limits.save("sw", replace(held, state=limits.CLOSED, commit="landed-on-dev"))
    with patch("scripts.swarm.store.connect", side_effect=AssertionError("store must not be read")):
        assert guard.deny_reason({"tool_name": "Agent", "tool_input": {"name": "builder"}}) == ""


@pytest.mark.feature("order-time-limits")
def test_an_unrelated_missing_mission_does_not_open_an_ended_experts_order(
    monkeypatch: pytest.MonkeyPatch, mission_file: Path, store: RedisStore
) -> None:
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    store.update("sw", gates={"order-expert": "enforce"})
    limits.hold("sw", ORDER, DUE, SET)
    start(monkeypatch, mission_file, ON_ORDER, EARLY)
    expert_lineage.stop(store, "sw", "expert-1", MASTER, "order work ended", int(LATE.timestamp() * 1000))
    start(monkeypatch, mission_file, GOOD, LATE)
    unrelated = expert_lineage.get(store, "sw", "expert-2")
    store.redis.hdel(store.key("sw", expert_lineage.MISSIONS), unrelated.mission.rpartition("/")[2])
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"tool_name": "Agent", "tool_input": {"name": "builder"}})))
    assert guard.main() == 2


@pytest.mark.feature("order-time-limits")
def test_the_fresh_deadline_check_detects_a_guard_that_accepts_ended_experts() -> None:
    from scripts.feature_checks import deadline_expert

    assert deadline_expert.named_running()
    with patch.object(limits, "live_refusal", return_value=""):
        assert not deadline_expert.named_running()
