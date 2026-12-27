"""The operator's time limits: caught from his typed words, kept beside the checkpoints, refused past the deadline
until an expert starts, closed only on a commit on dev."""

import io
import json
import os
import subprocess
from dataclasses import asdict
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from hooks.context import master_checkpoints
from profiles.package.roles._guards import order_limit as guard
from scripts import seat_brief
from scripts.swarm import checkpoints, limits, prompt

ORDER = "I want that delivered in the next hour no prs just dev fuxking work"
NOW = datetime(2026, 12, 22, 9, 22, 12, tzinfo=UTC)
LINE = "1222-092212: due 2026-12-22 10:22 UTC"
SEATED = {"AGENTIHOOKS_SWARM": "sw"}


@pytest.fixture(autouse=True)
def timers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    found.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: found)
    started: list[list[str]] = []
    monkeypatch.setattr(checkpoints, "SWARM_HOME", tmp_path / "swarm")
    monkeypatch.setattr(limits, "Popen", lambda command, **_: started.append(command))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    return started


def call(tool: str, session: str = "s", **inputs: Any) -> dict[str, Any]:
    return {"tool_name": tool, "tool_input": inputs, "session_id": session}


def past(hours: int) -> datetime:
    return datetime.now(UTC) - timedelta(hours=hours)


@pytest.mark.feature("order-time-limits")
def test_a_typed_limit_is_kept_at_once_with_its_two_timers_and_told_with_how_late_it_is(
    timers: list[list[str]],
) -> None:
    caught = limits.catch("sw", ORDER, NOW)
    assert caught is not None
    assert (caught.id, caught.words, caught.phrase) == ("1222-092212", ORDER, "in the next hour")
    assert (caught.set_at, caught.due) == ("2026-12-22T09:22:12+00:00", "2026-12-22T10:22:12+00:00")
    assert limits.catch("sw", "Lessons dont fucking work mate", NOW) is None
    assert [command[:7] for command in timers] == [
        ["agentihooks", "timer", "add", "--at", "2026-12-22T09:52:12+00:00", "--seat", "master@sw"],
        ["agentihooks", "timer", "add", "--at", "2026-12-22T10:22:12+00:00", "--seat", "master@sw"],
    ]
    assert timers[0][7] == f'{limits.HALF}{LINE}, 30 min left. His words: "{ORDER}"{limits.STILL}'
    assert timers[1][7] == f'{limits.PASSED}{LINE}, 0 min LATE. His words: "{ORDER}"{limits.STILL}'
    told = limits.told("sw", caught, NOW)
    assert told.startswith(f'{limits.CAUGHT}\nTime limit caught: due 2026-12-22 10:22 UTC ("in the next hour"). ')
    assert f'Wrong catch: agentihooks seat limits drop 1222-092212 "<reason>".\n{limits.STATUS}\n{LINE}' in told
    late = limits.told("sw", None, NOW + timedelta(hours=8, minutes=14))
    assert late == f'{limits.STATUS}\n{LINE}, 7 h 14 min LATE. His words: "{ORDER}"'
    assert limits.told("other", None, NOW) == ""


@pytest.mark.feature("order-time-limits")
def test_a_timer_that_cannot_start_and_a_file_that_cannot_be_read_change_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise OSError("no agentihooks on this computer")

    monkeypatch.setattr(limits, "Popen", refuse)
    first = limits.hold("sw", "task words", NOW + timedelta(minutes=10), NOW)
    second = limits.hold("sw", "other words", NOW + timedelta(minutes=10), NOW)
    (limits.directory("sw") / "broken.json").write_text("{not json")
    (limits.directory("sw") / "short.json").write_text('{"id": "x"}')
    for name, change in (("naive", {"due": "2026-12-22T10:00:00"}), ("number", {"words": 5}), ("date", {"due": 5})):
        (limits.directory("sw") / f"{name}.json").write_text(json.dumps(asdict(first) | {"id": name} | change))
    assert (first.id, second.id) == ("1222-092212", "1222-092212-2")
    assert limits.kept("sw") == [first, second] == limits.opened("sw")
    assert limits.block("sw").startswith(f"{limits.STATUS}\n{first.id}: due ")


@pytest.mark.feature("order-time-limits")
def test_past_the_deadline_a_master_starts_no_builder_until_it_started_an_expert_with_a_handoff_between(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    builder = call("Agent", subagent_type="general-purpose", prompt="build it")
    launch = call("Bash", command="agentihooks init-agent --profile engineer --prompt x")
    assert guard.deny_reason(builder) == ""
    limits.hold("sw", "not due yet", datetime.now(UTC) + timedelta(minutes=30), datetime.now(UTC))
    assert guard.deny_reason(builder) == ""
    held = limits.hold("sw", ORDER, past(7), past(8))
    refused = guard.deny_reason(builder)
    assert refused.startswith(f"{limits.REFUSAL.format(slug='sw')}\n{held.id}: due ")
    assert refused.endswith(f', 7 h 0 min LATE. His words: "{ORDER}"') and "not due yet" not in refused
    assert guard.deny_reason(launch) == guard.deny_reason(call("Task", "successor", subagent_type="")) == refused
    assert guard.deny_reason(call("Agent", subagent_type="Explore")) == ""
    assert guard.deny_reason(call("Agent", subagent_type="task-completion-reviewer")) == ""
    assert guard.deny_reason(call("Bash", command="agentihooks seat limits")) == ""
    assert guard.deny_reason(call("Bash", command="agentihooks init-agent --handoff")) == ""
    assert guard.deny_reason(call("Bash", command="agentihooks init-agent --handoff=doc.md --profile master")) == ""
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(builder)))
    assert guard.main() == 2
    assert capsys.readouterr().err == f"{refused}\n"
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK")
    assert guard.deny_reason(builder) == ""
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    assert guard.deny_reason(call("Bash", "successor", command="agentihooks swarm sw expert status")) == ""
    assert guard.deny_reason(builder) == refused
    assert guard.deny_reason(call("Bash", "successor", command="agentihooks swarm sw expert start m.md")) == ""
    assert guard.deny_reason(builder) == guard.deny_reason(launch) == ""
    assert [limit.id for limit in limits.opened("sw") if limit.expert] == [held.id]
    second = limits.hold("sw", "second order", past(1), past(2))
    again = guard.deny_reason(builder)
    assert f"\n{second.id}: due " in again and again.endswith(', 1 h 0 min LATE. His words: "second order"')
    assert guard.deny_reason(call("Agent", name="order-expert", subagent_type="general-purpose")) == ""
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(builder)))
    assert guard.main() == 0
    monkeypatch.setattr(limits, "refusal", lambda *_: 1 / 0)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(builder)))
    assert guard.main() == 0
    assert capsys.readouterr().out == guard.BROKEN.format(error="division by zero") + "\n"


@pytest.mark.feature("order-time-limits")
def test_the_listing_says_since_when_an_expert_is_on_a_passed_limit() -> None:
    limits.hold("sw", ORDER, NOW + timedelta(hours=1), NOW)
    late = NOW + timedelta(hours=8)
    assert limits.status("sw", late) == f'{limits.STATUS}\n{LINE}, 7 h 0 min LATE. His words: "{ORDER}"'
    started = (NOW + timedelta(hours=1, minutes=3)).astimezone(timezone(timedelta(hours=2)))
    assert limits.refusal("sw", started, expert=True) == ""
    worked = f'{LINE}, 7 h 0 min LATE, an expert is on it since 2026-12-22 10:25 UTC. His words: "{ORDER}"'
    assert limits.status("sw", late) == limits.told("sw", None, late) == f"{limits.STATUS}\n{worked}"
    assert ', an expert is on it since 2026-12-22 10:25 UTC. His words: "' in limits.block("sw")
    assert limits.notices("sw", late) == []


@pytest.mark.feature("order-time-limits")
def test_a_limit_closes_only_on_a_commit_on_dev_with_a_line_seen_live_and_a_wrong_catch_drops_with_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    before = {**os.environ, "GIT_COMMITTER_DATE": "2026-12-21T00:00:00+00:00"}
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "before the order"], check=True, env=before)
    old = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "on dev"], check=True)
    on_dev = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*git, "update-ref", "refs/remotes/origin/dev", on_dev], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "ahead of dev"], check=True)
    ahead = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    monkeypatch.chdir(repo)
    kept = limits.catch("sw", ORDER, NOW)
    assert kept is not None
    wrong = limits.hold("sw", "I gave an hour", NOW + timedelta(hours=1), NOW + timedelta(seconds=1), "gave an hour")
    assert seat_brief.main(["limits"], SEATED) == 0
    listing = capsys.readouterr().out
    assert listing.startswith(f"{limits.STATUS}\n{LINE}, ") and f"\n{wrong.id}: due " in listing
    lists = "agentihooks seat limits lists them"
    for arguments, fault in (
        (["close", kept.id, "--commit", on_dev], limits.CLOSING),
        (["close", kept.id, "--commit", ahead, "--seen", "saw it"], f"commit {ahead} is not on origin/dev in "),
        (["close", kept.id, "--commit", old, "--seen", "saw it"], f"commit {old} is not on origin/dev in "),
        (["close", kept.id, "--commit", "0" * 40, "--seen", "saw it"], f"commit {'0' * 40} is not on origin/dev in "),
        (["close", "nope", "--commit", on_dev, "--seen", "saw it"], f"no open time limit nope; {lists}"),
        (["close"], f"no open time limit (no id given); {lists}"),
        (["drop", wrong.id], f'agentihooks seat limits drop {wrong.id} "<reason>" needs the reason'),
    ):
        assert seat_brief.main(["limits", *arguments], SEATED) == 1
        assert capsys.readouterr().err.startswith(f"seat brief: {fault}")
    assert (
        seat_brief.main(["limits", "close", kept.id, "--commit", on_dev, "--seen", " the brief printed it "], SEATED)
        == 0
    )
    assert seat_brief.main(["limits", "drop", wrong.id, "a reminder, no new limit", "--slug", "sw"], {}) == 0
    assert capsys.readouterr().out == f"closed {kept.id}\ndropped {wrong.id}\n"
    assert [(limit.state, limit.commit, limit.note) for limit in limits.kept("sw")] == [
        ("closed", on_dev, "the brief printed it"),
        ("dropped", "", "a reminder, no new limit"),
    ]
    assert seat_brief.main(["limits"], SEATED) == 0
    assert seat_brief.main(["limits"], {}) == 0
    assert capsys.readouterr().out == f"none\n{seat_brief.NO_SEAT}\n"
    assert seat_brief.main(["limits", "hold", "task t-1 has not moved", "--slug", "sw"], {}) == 0
    [held] = limits.opened("sw")
    assert capsys.readouterr().out == f"held {held.id}\n"
    assert (held.words, held.due) == ("task t-1 has not moved", held.set_at)
    assert limits.refusal("sw", datetime.now(UTC)).endswith('LATE. His words: "task t-1 has not moved"')
    assert limits.refusal("sw", datetime.now(UTC), expert=True) == ""
    assert limits.refusal("sw", datetime.now(UTC)) == ""
    assert [limit.id for limit in limits.opened("sw")] == [held.id]


@pytest.mark.feature("order-time-limits")
def test_the_prompt_hook_catches_a_typed_limit_for_a_master_only_and_never_fails_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks import hook_manager

    injected: list[str] = []
    monkeypatch.setattr("hooks.common.inject_context", lambda text, **_: injected.append(text))
    payload = {"session_id": "s", "prompt": ORDER}
    hook_manager._order_limits(payload, False)
    assert injected == [] and limits.kept("sw") == []
    hook_manager._order_limits(payload, True)
    [kept] = limits.kept("sw")
    assert kept.words == ORDER and injected[0].startswith(f"{limits.CAUGHT}\nTime limit caught: due ")
    assert f'drop {kept.id} "<reason>".\n{limits.STATUS}\n{kept.id}: due ' in injected[0]
    hook_manager._order_limits({"session_id": "s", "prompt": "how is the work going"}, True)
    assert injected[1].startswith(f"{limits.STATUS}\n{kept.id}: due ") and len(limits.kept("sw")) == 1
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK")
    hook_manager._order_limits(payload, True)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    monkeypatch.setattr(master_checkpoints, "limits", lambda *_: json.loads("{not json"))
    hook_manager._order_limits(payload, True)
    assert len(injected) == 2 and len(limits.kept("sw")) == 1


@pytest.mark.feature("order-time-limits")
def test_an_open_limit_stands_first_in_what_a_new_master_of_the_seat_reads() -> None:
    assert limits.block("sw") == ""
    held = limits.hold("sw", ORDER, past(7), past(8))
    block = limits.block("sw")
    assert block.startswith(f"{limits.STATUS}\n{held.id}: due ")
    assert block.endswith(f', 7 h 0 min LATE. His words: "{ORDER}"\n\n')
    assert block.rstrip() in prompt.build_master("sw", "/repo", "master@000001-1001", {})
