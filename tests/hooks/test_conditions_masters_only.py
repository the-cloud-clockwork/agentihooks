"""A swarm engineer, ci, planner, dispatcher or reviewer does not change conditions; every other session does, in a
swarm or outside one, and every session still reads them."""

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

import hooks.hook_manager as hm
from hooks.context import conditions, master_coding
from hooks.mcp import _session
from scripts.quick import member, registry
from tests import test_condition_tools as base
from tests.swarm_ledger import legacy_page

pytestmark = pytest.mark.unit

bundle = base.bundle
tools = base.tools

Tools = dict[str, Callable[..., str]]

SID = "sid-masters-only"
PAST = "past the conditions gate"
SEAT_NAMES = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_SWARM_LANE", "AGENTIHOOKS_AGENT_NAME")
NO_SWARM = ("", "", "")
REFUSED = {
    "engineer": ("demo", "t12", "eng"),
    "ci": ("demo", "t7", "ci"),
    "planner": ("demo", "t9", "plan"),
    "dispatcher": ("demo", "t4", "dispatch"),
    "reviewer": ("demo", "t5", "review"),
}
ALLOWED = {
    "slave": ("demo", "t1", "slave"),
    "expert": ("demo", "t2", "expert"),
    "an unrecognised lane": ("demo", "t3", "qa"),
    "no swarm binding": NO_SWARM,
}
MASTERS = {"front door": ("demo", "master", "master"), "backend": ("demo", "master-2", "master")}
FOLDERS = (
    ".claude/conditions",
    ".agentihooks/conditions",
    "profiles/package/conditions",
    "profiles/package/roles/engineer/.claude/conditions",
)
SHELL_WRITES = (
    "touch {folder}/pre-bash-x.sh",
    "rm -rf {folder}",
    "cp /tmp/x '{folder}'/pre-bash-x.sh",
    "for f in a b; do cp $f {folder}/; done",
    "sed -i s/a/b/ {folder}/pre-bash-x.sh",
    "sed -n '1,9w {folder}/pre-bash-y.sh' /tmp/x",
    "cat > {folder}/pre-any-x.sh <<'EOF'\nexit 0\nEOF",
    "git show HEAD:a.sh > {folder}/pre-bash-x.sh",
    "cat {folder}/pre-bash-x.sh > $D/copy.sh",
    "python3 -c \"open('{folder}/pre-a-b.sh','w')\"",
    "find {folder} -name '*.sh' -delete",
    "find {folder} -name '*.sh' -execdir rm {{}} +",
    "git checkout dev -- {folder}/pre-bash-x.sh",
    "git -c core.pager=cat rm {folder}/pre-bash-x.sh",
    "agentihooks swarm demo publish -m 'Add it' {folder}/pre-bash-x.sh",
    "python3 -m scripts.github_app_cli exec -- agentihooks swarm demo publish -m 'Add it' {folder}/pre-bash-x.sh",
)
SHELL_READS = (
    "ls -la {folder}",
    "cat {folder}/pre-bash-x.sh 2>/dev/null | head",
    "sed -n 1,40p {folder}/pre-bash-x.sh > /tmp/copy.sh",
    "find {folder} -name '*.sh'",
    'for f in {folder}/*; do echo "== $f"; cat "$f"; done',
    "git add {folder}/pre-bash-x.sh && git commit -m 'Add a condition' && git push origin HEAD",
    "git --no-pager diff -- {folder}; git status",
    "agentihooks conditions list --tool Bash; ls {folder}",
)


def _sit(monkeypatch: pytest.MonkeyPatch, swarm: str, task: str, lane: str) -> None:
    for name, value in zip(SEAT_NAMES, (swarm, task, lane, f"{lane}@{swarm}" if swarm else "")):
        if value:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def handler(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "ah"))
    monkeypatch.setattr("hooks.config.QUOTA_POLICY_ENABLED", True)
    monkeypatch.setattr("hooks.context.conditions.pre_effect", Mock(return_value=None))
    monkeypatch.setattr("hooks.context.quota_policy.pretool", Mock(return_value=(PAST, None)))


def _verdict(tool: str, tool_input: dict[str, Any], cwd: Path, **payload: str) -> str:
    call = {"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": tool, "tool_input": tool_input}
    with pytest.raises(hm.BlockAction) as stopped:
        hm.on_pre_tool_use({**call, "cwd": str(cwd), **payload})
    return str(stopped.value)


def _writes(root: Path) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = [
        ("mcp__agentihooks__condition_set", {"step": "pre"}),
        ("mcp__agentihooks__condition_clear", {"file": "x"}),
    ]
    for folder in FOLDERS:
        path = f"{root}/{folder}/pre-bash-x.sh"
        calls += [
            ("Write", {"file_path": path, "content": "exit 2"}),
            ("Edit", {"file_path": f"{folder}/pre-bash-x.sh", "old_string": "a", "new_string": "b"}),
            ("Edit", {"file_path": f"{root}/notes.md", "file_paths": [f"{root}/notes.md", path]}),
            ("mcp__serena__replace_content", {"relative_path": path, "needle": "a", "repl": "b"}),
            *(("Bash", {"command": command.format(folder=folder)}) for command in SHELL_WRITES),
        ]
    calls.append(("Write", {"file_path": f"{root}/.claude/conditions/_finders/slop.py", "content": "x"}))
    calls.append(("Write", {"file_path": str(conditions.runtime_dir() / "pre-bash-x.sh"), "content": "x"}))
    calls.append(("Bash", {"command": f"cd {root}/.claude && tee conditions/pre-any-x.sh < /tmp/x"}))
    return calls


@pytest.mark.parametrize("seat", REFUSED)
@pytest.mark.feature("conditions-only-masters-set")
def test_a_swarm_worker_lane_is_refused_every_way(seat: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _sit(monkeypatch, *REFUSED[seat])
    refusal = conditions.MASTER_ONLY.format(slug=REFUSED[seat][0])
    worktree = tmp_path / "dev" / "worktrees" / "repo" / "feature"
    verdicts = {json.dumps(call): _verdict(*call, worktree) for call in _writes(worktree)}
    assert {call: said for call, said in verdicts.items() if said != refusal} == {}


@pytest.mark.parametrize("seat", ALLOWED)
@pytest.mark.feature("conditions-only-masters-set")
def test_a_slave_expert_unrecognised_lane_or_unbound_session_passes_every_way(
    seat: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *ALLOWED[seat])
    verdicts = {json.dumps(call): _verdict(*call, tmp_path) for call in _writes(tmp_path)}
    assert {call: said for call, said in verdicts.items() if said != PAST} == {}


@pytest.mark.parametrize("place", [".claude", ".agentihooks", "profiles/package"])
@pytest.mark.feature("conditions-only-masters-set")
def test_a_relative_write_from_beside_or_inside_the_folder_is_refused(
    place: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *REFUSED["engineer"])
    beside = tmp_path / place
    refusal = conditions.MASTER_ONLY.format(slug="demo")
    assert _verdict("Bash", {"command": "touch conditions/pre-bash-x.sh"}, beside) == refusal
    assert _verdict("Write", {"file_path": "conditions/pre-bash-x.sh"}, beside) == refusal
    assert _verdict("Bash", {"command": "touch pre-bash-x.sh"}, beside / "conditions") == refusal
    assert _verdict("Write", {"file_path": "pre-bash-x.sh"}, beside / "conditions") == refusal


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'cd .claude && touch conditions/pre-bash-x.sh'",
        "if cd .claude; then touch conditions/pre-bash-x.sh; fi",
        "cd .claude || exit 1; touch conditions/pre-bash-x.sh",
        "pushd .claude && touch conditions/pre-bash-x.sh",
        "cd .claude;>conditions/pre-bash-x.sh",
        "sed -n 'p;w .claude/conditions/pre-bash-y.sh' /tmp/x",
        "sed -n '1p\nw .claude/conditions/pre-bash-y.sh' /tmp/x",
        "sed s/a/b/ \\\n  -i .claude/conditions/pre-bash-x.sh",
    ],
)
@pytest.mark.feature("conditions-only-masters-set")
def test_a_write_after_entering_the_folder_or_split_over_lines_is_refused(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *REFUSED["engineer"])
    assert _verdict("Bash", {"command": command}, tmp_path) == conditions.MASTER_ONLY.format(slug="demo")


def _assert_judged_at_once(judge: Callable[[str], str | None], part: str, end: str) -> None:
    """Hold the growth of *judge* between two lengths, which a starved machine slows alike, and its cost to a ceiling."""
    spent: dict[int, list[float]] = {12_500: [], 50_000: []}
    for _ in range(5):
        for length, costs in spent.items():
            command = part * (length // len(part)) + end
            started = time.thread_time()
            judge(command)
            costs.append(time.thread_time() - started)
    short, long = (min(costs) for costs in spent.values())
    assert long < 10 * short, f"four times the length took {long / short:.1f} times the processor time"
    assert long < 3, f"the long command took {long:.1f} seconds of processor time"


@pytest.mark.parametrize(
    ("part", "end", "refused"),
    [
        ("cd .claude && ", "ls", False),
        ("cd .claude && ", "touch conditions/pre-bash-x.sh", True),
        ("sed x ", "; ls .claude/conditions", False),
        ("agentihooks swarm x ", "; ls .claude/conditions", False),
    ],
)
@pytest.mark.feature("conditions-only-masters-set")
def test_a_very_long_command_is_judged_at_once(
    part: str, end: str, refused: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *REFUSED["engineer"])

    def judge(command: str) -> str | None:
        return conditions.write_guard("Bash", {"command": command}, SID, str(tmp_path))

    _assert_judged_at_once(judge, part, end)
    said = judge(part * (50_000 // len(part)) + end)
    assert said == (conditions.MASTER_ONLY.format(slug="demo") if refused else None)


@pytest.mark.feature("conditions-only-masters-set")
def test_a_judge_that_reads_the_rest_of_the_command_at_every_word_is_not_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *REFUSED["engineer"])

    def slow(command: str) -> str | None:
        re.findall(r"cd(?=.*~)", command)
        return conditions.write_guard("Bash", {"command": command}, SID, str(tmp_path))

    with pytest.raises(AssertionError, match="four times the length"):
        _assert_judged_at_once(slow, "cd .claude && ", "ls")


@pytest.mark.parametrize("seat", REFUSED)
@pytest.mark.feature("conditions-only-masters-set")
def test_reading_and_committing_stay_open_to_every_session(
    seat: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *REFUSED[seat])
    commands = [command.format(folder=folder) for command in SHELL_READS for folder in FOLDERS]
    assert {c: said for c in commands if (said := _verdict("Bash", {"command": c}, tmp_path)) != PAST} == {}
    assert _verdict("mcp__agentihooks__condition_list", {}, tmp_path) == PAST


@pytest.mark.feature("conditions-only-masters-set")
def test_a_copy_to_a_relative_file_is_refused_when_the_session_folder_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *REFUSED["engineer"])
    copy = {"command": "cat .claude/conditions/pre-bash-x.sh > copy.sh"}
    assert conditions.write_guard("Bash", copy, SID, str(tmp_path)) is None
    assert conditions.write_guard("Bash", copy, SID) == conditions.MASTER_ONLY.format(slug="demo")


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Write", {"file_path": "/repo/docs/guide.md", "content": "put it in .claude/conditions/ and rm it later"}),
        ("Write", {"file_path": "/repo/hooks/context/conditions.py", "content": "x"}),
        ("Edit", {"file_path": "/repo/docs/hooks/conditions.md", "old_string": "a", "new_string": "b"}),
        ("Bash", {"command": "cat > docs/a.md <<'EOF'\ntouch .claude/conditions/pre-bash-x.sh\nEOF"}),
        ("Bash", {"command": "ruff format hooks/context/conditions.py"}),
        ("Bash", {"command": "ruff format /h/.agentihooks/trees/r/hooks/context/conditions.py"}),
    ],
)
@pytest.mark.feature("conditions-only-masters-set")
def test_a_write_beside_condition_folders_stays_open(
    tool: str, tool_input: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *REFUSED["engineer"])
    assert _verdict(tool, tool_input, tmp_path) == PAST


@pytest.mark.parametrize("seat", ["engineer", "ci"])
@pytest.mark.feature("conditions-only-masters-set")
def test_the_words_set_a_condition_open_nothing(seat: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _sit(monkeypatch, *REFUSED[seat])
    monkeypatch.setattr("hooks._async.fork_and_call", lambda *args, **kwargs: None)
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    words = "set a condition that blocks rm -rf"
    relay = {"relayed_by": "master@demo", "relayed_from": "master pane", "quote": words}
    comments = [{"id": "c-1", "by": "operator", "at": 1, "text": words, **marks} for marks in ({}, relay)]
    members = {"master@demo": {"role": "orchestrator"}}
    legacy_page.store(tmp_path, "demo", {"tasks": [{"id": "t12", "comments": comments}], "_meta": {"members": members}})
    prompt = {"hook_event_name": "UserPromptSubmit", "session_id": SID, "cwd": str(tmp_path), "prompt": words}
    hm.on_user_prompt_submit(prompt)
    refusal = conditions.MASTER_ONLY.format(slug=REFUSED[seat][0])
    assert _verdict("mcp__agentihooks__condition_set", {"step": "pre"}, tmp_path) == refusal
    assert _verdict("Write", {"file_path": f"{tmp_path}/.claude/conditions/pre-bash-x.sh"}, tmp_path) == refusal
    assert _verdict("Bash", {"command": "touch .claude/conditions/pre-bash-x.sh"}, tmp_path) == refusal


@pytest.mark.parametrize("agent", [{}, {"agent_id": "child-a"}])
@pytest.mark.parametrize("seat", [*MASTERS, "taken by hand"])
@pytest.mark.feature("conditions-only-masters-set")
def test_a_master_and_its_sub_agent_write_conditions_with_no_operator_words(
    seat: str, agent: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *MASTERS.get(seat, NO_SWARM))
    if seat not in MASTERS:
        master_coding.record_seat(SID, "demo", "master@demo")
    verdicts = {json.dumps(call): _verdict(*call, tmp_path, **agent) for call in _writes(tmp_path)}
    assert {call: said for call, said in verdicts.items() if said != PAST} == {}


@pytest.mark.parametrize("seat", [*MASTERS, "taken by hand"])
@pytest.mark.feature("conditions-only-masters-set")
def test_a_master_creates_changes_and_removes_a_condition_through_the_tools(
    seat: str, bundle: Path, tools: Tools, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *MASTERS.get(seat, NO_SWARM))
    if seat not in MASTERS:
        master_coding.record_seat(SID, "demo", "master@demo")
        monkeypatch.setattr("hooks.context.broadcast.live_session_ids", lambda pid: [SID])
    asked = {"step": "pre", "matcher": "webfetch", "name": "note"}
    created = json.loads(tools["condition_set"](**asked, script="echo one"))
    changed = json.loads(tools["condition_set"](**asked, script="echo two", replace=True))
    path = bundle / ".claude" / "conditions" / "pre-webfetch-note.sh"
    assert created["path"] == changed["path"] == str(path)
    assert path.read_text().endswith("echo two\n")
    assert json.loads(tools["condition_clear"](path.name, cwd=str(tmp_path)))["success"] is True
    assert not path.exists()


@pytest.mark.parametrize("seat", REFUSED)
@pytest.mark.feature("conditions-only-masters-set")
def test_the_tools_refuse_a_worker_lane(seat: str, bundle: Path, tools: Tools, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = bundle / ".claude" / "conditions" / "pre-webfetch-kept.sh"
    kept.parent.mkdir(parents=True)
    kept.write_text("exit 0\n")
    _sit(monkeypatch, *REFUSED[seat])
    monkeypatch.setattr("hooks.context.broadcast.live_session_ids", lambda pid: [SID])
    refused = {"success": False, "error": conditions.MASTER_ONLY.format(slug=REFUSED[seat][0])}
    made = tools["condition_set"](step="pre", matcher="webfetch", name="note", script="exit 0")
    assert json.loads(made) == refused
    assert json.loads(tools["condition_clear"](kept.name)) == refused
    assert [path.name for path in kept.parent.iterdir()] == [kept.name]


@pytest.mark.parametrize("seat", ALLOWED)
@pytest.mark.feature("conditions-only-masters-set")
def test_the_tools_allow_a_slave_expert_unrecognised_lane_or_unbound_session(
    seat: str, bundle: Path, tools: Tools, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *ALLOWED[seat])
    monkeypatch.setattr("hooks.context.broadcast.live_session_ids", lambda pid: [SID])
    asked = {"step": "pre", "matcher": "webfetch", "name": "note"}
    created = json.loads(tools["condition_set"](**asked, script="exit 0"))
    assert created["success"] is True
    path = bundle / ".claude" / "conditions" / "pre-webfetch-note.sh"
    assert json.loads(tools["condition_clear"](path.name, cwd=str(tmp_path)))["success"] is True


@pytest.mark.feature("conditions-only-masters-set")
def test_an_unidentifiable_caller_passes_because_write_guard_already_filtered_it(
    bundle: Path, tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    made = json.loads(tools["condition_set"](step="pre", matcher="webfetch", name="note", script="exit 0"))
    assert made["success"] is True, made


@pytest.mark.parametrize(("seat", "refused"), [("master", False), ("eng-1", True)])
@pytest.mark.feature("conditions-only-masters-set")
def test_a_quick_swarm_master_sets_conditions_and_its_members_do_not(
    seat: str, refused: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sit(monkeypatch, *NO_SWARM)
    monkeypatch.setenv("AGENTIHOOKS_QUICK_SWARM", "quick-demo")
    held = registry.Seat(1, seat, "p1", "claude", f"quick-demo-{seat}", SID)
    found = member.Member(tmp_path, registry.Swarm("quick-demo", str(tmp_path), (held,)), held)
    monkeypatch.setattr(member, "find", lambda environ: found)
    write = {"file_path": f"{tmp_path}/.claude/conditions/pre-bash-x.sh", "content": "exit 2"}
    said = conditions.write_guard("Write", write, SID, str(tmp_path))
    assert said == (conditions.QUICK_MASTER_ONLY if refused else None)
    assert conditions.write_guard("Write", write, "another-session", str(tmp_path)) == conditions.QUICK_MASTER_ONLY


@pytest.mark.parametrize(
    ("seat", "bound", "held"), [("master", SID, True), ("master", "another-session", False), ("eng-1", SID, False)]
)
@pytest.mark.feature("conditions-only-masters-set")
def test_a_network_server_knows_a_quick_swarm_master_by_the_process_that_calls(
    seat: str, bound: str, held: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.mcp import _peer

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    launched = {member.DIR_ENV: str(tmp_path), member.SEAT_ENV: seat}
    registry.save(
        tmp_path,
        registry.Swarm("quick-demo", str(tmp_path), (registry.Seat(1, seat, "p1", "claude", "quick", bound),)),
    )
    monkeypatch.setattr(_peer, "caller_pid", lambda: 4242)
    monkeypatch.setattr(_peer, "environment", lambda pid, names: {k: launched[k] for k in names if k in launched})
    monkeypatch.setattr("hooks.context.broadcast.live_session_ids", lambda pid: [SID] if pid == 4242 else [])
    if held:
        conditions.require_master()
    else:
        with pytest.raises(conditions.ConditionError):
            conditions.require_master()


@pytest.mark.feature("conditions-only-masters-set")
def test_a_network_server_allows_a_verified_real_swarm_lane_that_is_not_a_worker(
    bundle: Path, tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.mcp import _peer

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    launched = {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SWARM_LANE": "slave", "AGENTIHOOKS_SWARM_TASK": "t1"}
    monkeypatch.setattr(_peer, "caller_pid", lambda: 4242)
    monkeypatch.setattr(_peer, "environment", lambda pid, names: {k: launched[k] for k in names if k in launched})
    monkeypatch.setattr("hooks.context.broadcast.live_session_ids", lambda pid: [])
    conditions.require_master()


@pytest.mark.feature("conditions-only-masters-set")
def test_a_network_server_refuses_a_verified_real_swarm_worker_lane_by_its_real_slug(
    bundle: Path, tools: Tools, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.mcp import _peer

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    launched = {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SWARM_LANE": "eng", "AGENTIHOOKS_SWARM_TASK": "t1"}
    monkeypatch.setattr(_peer, "caller_pid", lambda: 4242)
    monkeypatch.setattr(_peer, "environment", lambda pid, names: {k: launched[k] for k in names if k in launched})
    monkeypatch.setattr("hooks.context.broadcast.live_session_ids", lambda pid: [])
    with pytest.raises(conditions.ConditionError) as raised:
        conditions.require_master()
    assert str(raised.value) == conditions.MASTER_ONLY.format(slug="rig")
