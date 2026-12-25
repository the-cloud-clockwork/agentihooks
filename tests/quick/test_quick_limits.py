"""The operator's typed time limits for a quick swarm master: kept in the quick folder, told by the quick tick, refused
past the deadline, read by a successor, with no Redis and no ledger."""

import json
import subprocess
import sys
import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from hooks.context import conditions, master_checkpoints
from profiles.package.roles._guards import order_limit as guard
from scripts import seat_brief
from scripts.quick import completion, launch, member, paths, registry, room, tick
from scripts.quick.layout import MASTER
from scripts.swarm import limits
from tests.quick.test_room_tick_launch import FakeHerdr

pytestmark = pytest.mark.unit

ORDER = "I want that delivered in the next hour"
QUICK = "quick-6d0c893d"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A live quick swarm whose first master is found by its pane alone, as the session that ran quick up is."""

    def refuse(*_: Any, **__: Any) -> None:
        pytest.fail("a quick swarm asked for the scheduler")

    monkeypatch.setattr(limits, "Popen", refuse)
    quick = tmp_path / QUICK
    seats = (
        registry.Seat(1, MASTER, "w1:p1", "claude", f"{QUICK}-master", session_id="first"),
        registry.Seat(2, "eng-1", "w1:p2", "claude", f"{QUICK}-eng-1"),
    )
    registry.save(quick, registry.Swarm(QUICK, str(tmp_path), seats))
    paths.create(quick, [MASTER, "eng-1"])
    for name in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", member.DIR_ENV, member.SEAT_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    paths.register({"AGENTIHOOKS_HOME": str(tmp_path / "home")}, QUICK, quick)
    return quick


def _typed(words: str) -> str:
    return master_checkpoints.limits({"session_id": "s", "prompt": words}, True)


def _call(tool: str, **inputs: Any) -> str:
    return guard.deny_reason({"tool_name": tool, "tool_input": inputs, "session_id": "s"})


@pytest.mark.feature("quick-time-limits")
def test_a_limit_typed_to_a_quick_master_is_kept_in_the_quick_folder_and_told(folder: Path) -> None:
    told = _typed(ORDER)
    [kept] = limits.kept(str(folder))
    assert kept.words == ORDER and told.startswith(f"{limits.CAUGHT}\nTime limit caught: due ")
    assert (folder / "master" / "limits" / f"{kept.id}.json").is_file()
    assert _typed("how is the work going").startswith(f"{limits.STATUS}\n{kept.id}: due ")


@pytest.mark.feature("quick-time-limits")
def test_an_engineer_and_the_opening_prompt_of_a_successor_set_no_limit(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm = registry.load(folder)
    assert swarm is not None
    paths.handoff(folder, MASTER).write_text(f"## Next\nHe typed: {ORDER}")
    registry.set_state(folder, MASTER, registry.PENDING)
    found = member.find({member.DIR_ENV: str(folder), member.SEAT_ENV: MASTER})
    assert found is not None
    opening = launch.opening(found)
    paths.opening(folder, MASTER).write_text(opening)
    assert ORDER in opening and _typed(opening + "\n") == ""
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    assert _typed(ORDER) == ""
    assert limits.kept(str(folder)) == []


@pytest.mark.feature("quick-time-limits")
def test_past_the_deadline_a_quick_master_starts_no_builder_until_somebody_is_on_the_order(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    assert _call("Agent", subagent_type="general-purpose") == ""
    held = limits.hold(str(folder), ORDER, now - timedelta(hours=1), now - timedelta(hours=2))
    refused = _call("Agent", subagent_type="general-purpose")
    assert refused.startswith(limits.QUICK_REFUSAL.format(folder=folder)) and f"\n{held.id}: due " in refused
    assert "agentihooks swarm" not in refused
    assert _call("Bash", command="agentihooks init-agent --profile engineer") == refused
    hidden = f"agentihooks init-agent --prompt 'use agentihooks quick send for {held.id}'"
    assert _call("Bash", command=hidden) == refused
    assert _call("Bash", command=f"echo agentihooks quick send {held.id}") == ""
    assert _call("Agent", subagent_type="general-purpose") == refused
    assert _call("Agent", subagent_type="Explore") == ""
    assert _call("Bash", command='agentihooks quick send eng-1 "carry on"') == ""
    assert _call("Agent", subagent_type="general-purpose") == refused
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    assert _call("Agent", subagent_type="general-purpose") == ""
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    assert _call("Bash", command=f'agentihooks quick send eng-1 "{held.id}: take it now"') == ""
    assert _call("Agent", subagent_type="general-purpose") == ""
    limits.hold(str(folder), "second", now, now)
    assert _call("Agent", subagent_type="general-purpose") != ""
    assert _call("Agent", name="order-expert", subagent_type="general-purpose") == ""
    assert _call("Agent", subagent_type="general-purpose") == ""


@pytest.mark.feature("quick-time-limits")
def test_a_session_of_any_profile_carries_the_guard(folder: Path) -> None:
    name = "pre-agent+task+bash.agentihooks-order_limit.py"
    path = Path(__file__).parents[2] / "profiles" / "package" / "conditions" / name
    entry = {"file": name, "path": str(path), "ext": ".py", "source": "package"}
    builder = {"tool_name": "Agent", "tool_input": {}, "session_id": "s"}
    assert conditions.execute(entry, "pre", builder, 60) == {"returncode": 0, "stdout": "", "stderr": ""}
    limits.hold(str(folder), ORDER, datetime.now(UTC), datetime.now(UTC))
    refused = conditions.execute(entry, "pre", builder, 60)
    assert refused["returncode"] == 2 and ORDER in refused["stderr"]


PROBE = """
import io, json, runpy, sys, time
begun = time.perf_counter()
sys.stdin = io.StringIO(json.dumps({"tool_name": "Agent", "tool_input": {}, "session_id": "s"}))
code = runpy.run_path(sys.argv[1])["main"]()
heavy = [name for name in ("redis", "scripts.swarm.limits", "scripts.swarm.store", "hooks.secrets") if name in sys.modules]
print(json.dumps({"code": code, "heavy": heavy, "ms": round((time.perf_counter() - begun) * 1000)}))
"""


@pytest.mark.feature("quick-time-limits")
@pytest.mark.parametrize("pane", ["w9:p9", ""], ids=["in-a-herdr-pane", "outside-herdr"])
def test_the_guard_ends_before_it_loads_the_limits_in_a_session_that_is_no_master(
    folder: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    monkeypatch.setenv("HERDR_PANE_ID", pane)
    done = subprocess.run(
        [sys.executable, "-c", PROBE, str(guard.__file__)], capture_output=True, text=True, check=True, timeout=60
    )
    found = json.loads(done.stdout)
    warnings.warn(f"order limit guard, pane {pane or 'none'}: {found['ms']} ms", stacklevel=1)
    assert (found["code"], found["heavy"]) == (0, []) and found["ms"] < 1000, found


@pytest.mark.feature("quick-time-limits")
def test_the_checks_tell_the_master_at_half_the_time_and_at_the_deadline_once_each(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(completion, "Popen", lambda *_, **__: None)
    environ = {"AGENTIHOOKS_HOME": str(tmp_path / "home")}
    start = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    held = limits.hold(str(folder), ORDER, start + timedelta(hours=1), start)
    limits.hold(str(folder), "Completion check: x", start, start)
    told: list[list[str]] = []
    for minutes in (29, 30, 35, 59, 60, 65):
        tick.checks(environ, FakeHerdr(), (start + timedelta(minutes=minutes)).timestamp())
        told.append([str(line["text"]) for line in room.unread(folder, MASTER)])
    assert [len(lines) for lines in told] == [0, 1, 0, 0, 1, 0]
    assert told[1][0].startswith(f"{limits.HALF}{held.id}: due ") and "30 min left" in told[1][0]
    assert told[4][0].startswith(f"{limits.PASSED}{held.id}: due ")


@pytest.mark.feature("quick-time-limits")
def test_a_short_limit_that_ended_between_two_checks_is_told_with_its_half_time(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(completion, "Popen", lambda *_, **__: None)
    environ = {"AGENTIHOOKS_HOME": str(tmp_path / "home")}
    start = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
    held = limits.hold(str(folder), "in the next 6 minutes", start + timedelta(minutes=6), start)
    told: list[list[str]] = []
    for minutes in (2, 7, 12):
        tick.checks(environ, FakeHerdr(), (start + timedelta(minutes=minutes)).timestamp())
        told.append([str(line["text"]) for line in room.unread(folder, MASTER)])
    assert [len(lines) for lines in told] == [0, 1, 0]
    assert told[1][0].startswith(f"{limits.HALF}{limits.PASSED}{held.id}: due ")


@pytest.mark.feature("quick-time-limits")
def test_a_successor_reads_the_open_limits_in_its_brief_and_the_command_finds_them(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seated = {member.DIR_ENV: str(folder), member.SEAT_ENV: MASTER}
    assert seat_brief.main(["limits"], seated) == 0
    assert capsys.readouterr().out == "none\n"
    now = datetime.now(UTC)
    held = limits.hold(str(folder), ORDER, now + timedelta(hours=1), now)
    assert seat_brief.main(["brief"], seated) == 0
    printed = capsys.readouterr().out
    assert (
        printed.startswith(f"Seat {MASTER} of quick swarm {QUICK}.") and f"{limits.STATUS}\n{held.id}: due " in printed
    )
    assert seat_brief.main(["brief"], {**seated, member.SEAT_ENV: "eng-1"}) == 0
    assert held.id not in capsys.readouterr().out
    assert seat_brief.main(["limits", "drop", held.id, "a wrong catch"], seated) == 0
    assert limits.opened(str(folder)) == []


@pytest.mark.feature("quick-time-limits")
def test_a_limit_closes_on_the_default_branch_of_a_repository_without_dev(folder: Path, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    now = datetime.now(UTC) - timedelta(hours=1)
    held = limits.hold(str(folder), ORDER, now + timedelta(hours=1), now)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "landed"], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    with pytest.raises(ValueError, match="is not on origin/HEAD in "):
        limits.close(str(folder), held.id, head, "seen", repo)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/HEAD", head], check=True)
    assert limits.close(str(folder), held.id, head, "seen", repo).state == limits.CLOSED
