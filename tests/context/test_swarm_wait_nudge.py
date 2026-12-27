import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import hooks.context.swarm_wait_nudge as nudge
from hooks import hook_manager
from hooks.targets.emitter import flush
from scripts.gates import log
from scripts.swarm import idle

NAME = "engineer@abc123-0001"
WORKER = {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SWARM_TASK": "t7", "AGENTIHOOKS_AGENT_NAME": NAME}
TOLD = 'agentihooks swarm rig wait <minutes> --reason "<what you wait on>"'


@pytest.fixture
def redis(monkeypatch):
    from tests.store_double import StoreDouble

    fake = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: SimpleNamespace(redis=fake))
    return fake


def _bash(command, **extra):
    return {"tool_name": "Bash", "tool_input": {"command": command, **extra}}


def _declare(redis, slug="rig", name=NAME):
    idle.declare_wait(redis, slug, name, 10**15, "the after window", 1)


@pytest.mark.parametrize(
    "payload",
    [
        _bash("sleep 1800; python count.py"),
        _bash("cd ~/x && sleep 5m"),
        _bash('until [ "$(gh run view 1 --json status --jq .status)" = completed ]; do sleep 10; done'),
        _bash("while pgrep -f count.py\ndo\n  echo waiting\ndone"),
        _bash("sleep 3600 && python count.py", run_in_background=True),
        _bash('N=1800\n  sleep "$N"'),
        _bash("{ sleep $((60*5)); }"),
        _bash("for i in 1 2; do sleep 60; done"),
        _bash("if pgrep x; then sleep 5; fi"),
        _bash("nohup sleep 900 &"),
        _bash("timeout 600 sleep 5"),
        _bash("gh run watch 37671144724"),
        _bash("gh pr checks 1367 --watch --interval 30"),
        {"tool_name": "Monitor", "tool_input": {"command": "until gh pr checks 1; do sleep 30; done"}},
        {"tool_name": "sleep", "tool_input": {"duration_ms": 55000}},
        {"tool_name": "wait", "tool_input": {"cell_id": "measurement"}},
        {"tool_name": "write_stdin", "tool_input": {"session_id": 1, "chars": "", "yield_time_ms": 30000}},
        {"tool_name": "write_stdin", "tool_input": {"session_id": 1, "yield_time_ms": 30000}},
        _bash('text(await tools.exec_command({cmd:"sleep 55"}));'),
        _bash('const r = await tools.exec_command({ cmd: "cd ~/x && sleep 300", workdir: "/w" });'),
        _bash('await tools.exec_command({cmd:"ls"}); await tools.exec_command({cmd:"gh run watch 1"});'),
        _bash('await tools.exec_command({cmd:"echo \\$HOME"}); sleep 900'),
        _bash('await tools.exec_command({cmd:"echo \\$HOME"}); await tools.exec_command({cmd:"sleep 900"});'),
        _bash('await tools.exec_command({cmd:"sleep 900 \\$x"});'),
        _bash('await tools.exec_command({cmd:"sleep 900", workdir:"/a\\$b"});'),
        _bash('await tools.exec_command({workdir:"/w", cmd:"sleep 900"});'),
        _bash('await tools.exec_command({cmd:"sleep 900", workdir:"\\uZZ"});'),
        _bash('await tools.exec_command({cmd:"sleep 900 \\\\$x"});'),
        _bash('await tools.exec_command({cmd:"sleep 900 \\v"});'),
        _bash('await tools.exec_command({cmd:"sleep \\\n900"});'),
        _bash('await tools.exec_command({cmd:"ls\\nsleep 900"});'),
    ],
)
def test_a_worker_with_no_declared_wait_is_told_to_declare_it(redis, payload):
    told = nudge.nudge(payload, environ=WORKER)
    assert TOLD in told
    assert "You hold task t7" in told
    assert "agentihooks swarm rig wait --on checks <pr url> | reply <inbox item> | task <id>" in told
    assert 'agentihooks swarm rig progress --doing "<what>" --ends-when "<what>" at least every 30 minutes' in told


@pytest.mark.parametrize(
    "payload",
    [
        _bash("ls -la"),
        _bash("git commit -m 'Retry until the server answers'"),
        _bash('git commit -m "retry until green; do not force"'),
        _bash('gh pr comment 1 --body "wait until CI is green; do not merge"'),
        _bash("gh pr checks 1367"),
        _bash("python -c 'import time; time.sleep(1)'"),
        {"tool_name": "Monitor", "tool_input": {"command": "tail -f run.log"}},
        {"tool_name": "Monitor"},
        _bash('agentihooks swarm rig wait 30 --reason "the after window, until 21 32"'),
        {"tool_name": "Bash", "tool_input": {}},
        {"tool_name": "Bash"},
        {"tool_name": "Edit", "tool_input": {"file_path": "a.py"}},
        {"tool_name": "write_stdin", "tool_input": {"session_id": 1, "chars": "y\n", "yield_time_ms": 1000}},
        {"tool_name": "sleepy", "tool_input": {}},
        _bash('text(await tools.exec_command({cmd:"ls -la"}));'),
        _bash('await tools.exec_command({workdir:"/w"});'),
        _bash('await tools.exec_command({cmd:"sleep 900 \\uZZ"});'),
        _bash('await tools.exec_command({cmd:"sleep 900'),
        {"tool_name": "Read", "tool_input": {"command": "sleep 900"}},
        {"tool_name": "Edit", "tool_input": {"command": "gh run watch 1"}},
        _bash('text("sleep 55"); await tools.exec_command({cmd:"git status"});'),
    ],
)
def test_a_call_that_is_not_a_wait_is_not_told(redis, payload):
    assert nudge.nudge(payload, environ=WORKER) == ""


@pytest.mark.parametrize(
    "program", ["await tools.exec_command({cmd:'sleep 900'});", "await tools.exec_command({cmd:`sleep 900`});"]
)
def test_only_double_quoted_nested_commands_are_read(redis, program):
    assert nudge.nudge(_bash(program), environ=WORKER) == ""


def test_a_worker_with_a_declared_wait_is_not_told(redis):
    _declare(redis)
    assert nudge.nudge(_bash("sleep 600"), environ=WORKER) == ""


def test_a_wait_declared_by_another_agent_or_swarm_does_not_count(redis):
    _declare(redis, name="engineer@abc123-0002")
    _declare(redis, slug="other")
    assert TOLD in nudge.nudge(_bash("sleep 600"), environ=WORKER)


def test_a_worker_whose_declared_wait_ended_is_told_again(redis):
    _declare(redis)
    idle.end_wait(redis, "rig", NAME, 1)
    assert TOLD in nudge.nudge(_bash("sleep 600"), environ=WORKER)


def test_a_ci_worker_is_told(redis):
    environ = {**WORKER, "AGENTIHOOKS_AGENT_NAME": "ci@abc123-0003"}
    assert TOLD in nudge.nudge(_bash("sleep 600"), environ=environ)


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_AGENT_NAME": NAME},
        {"AGENTIHOOKS_SWARM_TASK": "t7", "AGENTIHOOKS_AGENT_NAME": NAME},
        {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SWARM_TASK": "t7"},
        {**WORKER, "AGENTIHOOKS_SWARM_TASK": "master", "AGENTIHOOKS_AGENT_NAME": "master@abc123-0002"},
    ],
)
def test_a_session_without_a_swarm_task_is_untouched(redis, environ):
    assert nudge.nudge(_bash("sleep 600"), environ=environ) == ""


@pytest.fixture
def worker(redis, monkeypatch):
    for key, value in WORKER.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AGENTIHOOKS_TARGET", raising=False)
    return redis


def _pre(capsys, payload):
    hook_manager.on_pre_tool_use({"session_id": "s1", "cwd": "/", **payload})
    flush("PreToolUse")
    return capsys.readouterr().out


def test_the_pre_tool_hook_carries_the_nudge_for_a_waiting_worker(worker, capsys):
    assert TOLD in _pre(capsys, _bash("sleep 900"))


def test_the_pre_tool_hook_logs_a_failed_lookup_and_adds_nothing(worker, monkeypatch, capsys):
    logged = []

    def broken(slug, name):
        raise RuntimeError("redis down")

    monkeypatch.setattr(nudge, "declared_wait", broken)
    monkeypatch.setattr(hook_manager, "log", lambda message, data=None: logged.append((message, data)))
    assert TOLD not in _pre(capsys, _bash("sleep 900"))
    assert ("swarm wait nudge failed", {"error": "redis down"}) in logged


def _post(capsys, payload):
    hook_manager.on_post_tool_use({"session_id": "s1", "cwd": "/", **payload})
    flush("PostToolUse")
    out = capsys.readouterr().out
    return json.loads(out).get("hookSpecificOutput", {}).get("additionalContext", "") if out.strip() else ""


def test_the_post_tool_hook_carries_the_nudge_where_the_pre_tool_event_cannot(worker, monkeypatch, capsys):
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    assert TOLD not in _pre(capsys, _bash("sleep 900"))
    assert TOLD in _post(capsys, _bash("sleep 900"))


def test_the_post_tool_hook_leaves_the_nudge_to_a_pre_tool_event_that_carries_it(worker, capsys):
    assert TOLD in _pre(capsys, _bash("sleep 900"))
    assert TOLD not in _post(capsys, _bash("sleep 900"))


def test_the_post_tool_hook_tells_nothing_once_a_wait_is_declared(worker, monkeypatch, capsys):
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    _declare(worker)
    assert TOLD not in _post(capsys, _bash("sleep 900"))


@pytest.mark.parametrize(
    "command",
    [
        "gh run watch 123",
        "gh run watch 123 --interval 60",
        "gh -R owner/repo run watch 123",
        "gh --repo owner/repo run watch 123",
        "gh --hostname github.com run watch 123",
        "gh -Rowner/repo run watch 123",
        "gh pr checks 456 --watch",
        "gh pr checks --watch=true 456",
        "cd repo && gh run watch 123 | tail -n 1",
        "gh pr checks 456 --watch; echo done",
        "bash -lc 'gh run watch 123'",
        "env DEBUG=api /usr/bin/gh run watch 123",
    ],
)
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_the_pre_tool_hook_refuses_independent_github_watches(worker, monkeypatch, capsys, command, target):
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    with pytest.raises(hook_manager.BlockAction, match="shared GitHub hourly quota") as blocked:
        _pre(capsys, _bash(command))
    assert "agentihooks swarm rig wait --on checks <pr url>" in str(blocked.value)
    assert str(blocked.value) == (
        "Independent GitHub watches spend the shared GitHub hourly quota. "
        "Use agentihooks swarm rig wait --on checks <pr url> or <run url>. "
        "The swarm tick resolves these waits centrally."
    )


def test_declaring_a_wait_does_not_allow_an_independent_github_watch(worker, capsys):
    _declare(worker)
    with pytest.raises(hook_manager.BlockAction, match="shared GitHub hourly quota"):
        _pre(capsys, _bash("gh run watch 123"))


@pytest.mark.parametrize(
    "command",
    [
        "gh run view 123 --json status",
        "gh pr checks 456",
        "gh pr checks 456 -w",
        "gh pr view 456 --json state",
        "gh api repos/owner/repo/actions/runs/123",
        "printf '%s' 'gh run watch 123'",
        "echo 'gh pr checks --watch'",
        "echo run watch",
        "gh api repos/owner/repo -f 'body=gh run watch 123'",
        "gh pr checks 456; echo --watch",
    ],
)
def test_the_pre_tool_hook_keeps_single_github_reads_and_literal_watch_text_allowed(worker, capsys, command):
    _pre(capsys, _bash(command))


@pytest.mark.parametrize("name", ["ci@abc123-0001", "engineer@abc123-0001"])
def test_each_swarm_worker_lane_is_refused_github_watches(worker, monkeypatch, capsys, name):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    with pytest.raises(hook_manager.BlockAction, match="shared GitHub hourly quota"):
        _pre(capsys, _bash("gh run watch 123"))


@pytest.mark.parametrize("missing", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME"])
def test_sessions_outside_the_swarm_worker_scope_can_watch(worker, monkeypatch, capsys, missing):
    monkeypatch.delenv(missing)
    _pre(capsys, _bash("gh run watch 123"))


def test_the_master_can_watch(worker, monkeypatch, capsys):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@abc123-0001")
    _pre(capsys, _bash("gh run watch 123"))


def test_a_monitor_cannot_start_an_independent_github_watch(worker):
    with pytest.raises(hook_manager.BlockAction, match="shared GitHub hourly quota"):
        nudge.check_github_watch({"tool_name": "Monitor", "tool_input": {"command": "gh run watch 123"}})


def test_a_monitor_command_alias_cannot_start_an_independent_github_watch(worker):
    with pytest.raises(hook_manager.BlockAction, match="shared GitHub hourly quota"):
        nudge.check_github_watch({"tool_name": "Monitor", "tool_input": {"cmd": "gh run watch 123"}})


CHECK_LOOPS = [
    ("Monitor", "r=1; while true; do gh run view $r --json status,conclusion,jobs; sleep 60; done"),
    ("Monitor", "until gh pr checks 15184 | grep -qv pending; do sleep 45; done"),
    ("Bash", "while :; do gh api repos/o/r/commits/abc/check-runs; sleep 30; done"),
    ("Bash", "while true; do\n  gh pr checks 15184\n  sleep 30\ndone"),
    ("Monitor", "bash -lc 'while true; do gh pr view 1 --json statusCheckRollup; sleep 60; done'"),
    ("Monitor", "until gh pr view --json=statusCheckRollup | grep -q SUCCESS; do sleep 45; done"),
    ("Monitor", "until [ \"$(gh run list -L 1 --json status --jq '.[0].status')\" = completed ]; do sleep 30; done"),
    ("Bash", "while true; do agentihooks swarm rig merge state https://github.com/o/r/pull/1; sleep 60; done"),
]


@pytest.mark.feature("swarm-worker-check-polling-refused")
@pytest.mark.parametrize(("tool", "command"), CHECK_LOOPS)
@pytest.mark.parametrize("name", [NAME, "ci@abc123-0001"])
def test_a_worker_cannot_loop_over_check_status(
    worker: object, monkeypatch: pytest.MonkeyPatch, tool: str, command: str, name: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    with pytest.raises(hook_manager.BlockAction, match="polls what the swarm already waits on") as blocked:
        nudge.check_github_watch({"tool_name": tool, "tool_input": {"command": command}})
    assert str(blocked.value) == (
        "A loop over GitHub check status polls what the swarm already waits on. "
        "Run agentihooks swarm rig wait --on checks <pr url> or <run url> and end the turn; "
        "the swarm ends the wait when the checks finish or turn red and tells you through the inbox. "
        "Single reads such as gh pr checks <pr> or gh run view <id> --log-failed stay allowed."
    )


@pytest.mark.feature("swarm-worker-check-polling-refused")
@pytest.mark.parametrize(("tool", "command"), CHECK_LOOPS)
def test_the_master_and_sessions_outside_the_swarm_can_loop_over_check_status(
    worker: object, monkeypatch: pytest.MonkeyPatch, tool: str, command: str
) -> None:
    payload = {"tool_name": tool, "tool_input": {"command": command}}
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@abc123-0001")
    assert nudge.check_github_watch(payload) is None
    monkeypatch.delenv("AGENTIHOOKS_SWARM")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", NAME)
    assert nudge.check_github_watch(payload) is None


@pytest.mark.feature("swarm-worker-check-polling-refused")
@pytest.mark.parametrize(
    "command",
    [
        "gh pr checks 15184",
        "gh run view 1 --log-failed",
        "gh run view 1 --job 2",
        "agentihooks swarm rig merge state https://github.com/o/r/pull/1",
        "gh run view 1 --json status,conclusion,jobs",
        "gh pr checks 15184 | while read name state rest; do echo $name; done",
        "while true; do gh run view 1 --log-failed; sleep 60; done",
        "while true; do gh run view --log-failed 1; sleep 60; done",
        "while true; do gh run view 1 --log=true; sleep 60; done",
        "while true; do gh pr view 1 --json state; sleep 60; done",
        "while true; do gh api repos/o/r/pulls/1; sleep 60; done",
        "while pgrep -f build; do sleep 30; done",
        "while true; do agentihooks swarm rig merge queue https://github.com/o/r/pull/1; sleep 60; done",
        'git commit -m "until the run\'s done"',
    ],
)
@pytest.mark.parametrize("tool", ["Bash", "Monitor"])
def test_a_worker_keeps_single_check_reads_and_other_loops(worker: object, tool: str, command: str) -> None:
    assert nudge.check_github_watch({"tool_name": tool, "tool_input": {"command": command}}) is None


JOB_IDS = "gh api repos/o/r/actions/runs/7/jobs --jq '.jobs[].id'"
JOB_PASS = "while read id; do gh api repos/o/r/check-runs/$id/annotations; done"
REFUSED_PASS = (
    "gh run view 51877123183 --json jobs --jq '.jobs[]|select(.conclusion==\"success\")|.databaseId' | while read -r j; "
    'do gh api "repos/the-cloud-clockwork/agentihooks/check-runs/$j/annotations" '
    "--jq '.[]|[.annotation_level,.title,.path,.message[0:250]]|@tsv'; done"
)


@pytest.mark.feature("swarm-worker-check-polling-refused")
@pytest.mark.parametrize(
    "command",
    [
        REFUSED_PASS,
        f"agentihooks msg close ab12 done; {REFUSED_PASS}; echo read >> proof.md; agentihooks swarm rig wait --on checks "
        "https://github.com/o/r/actions/runs/7 --reason 'the proofs run' | tail -1 | cut -c1-200",
        f"{JOB_IDS} | {JOB_PASS}",
        f"for id in $({JOB_IDS}); do gh api repos/o/r/check-runs/$id/annotations; done",
        f'{JOB_IDS} | while read -r id; do\n  gh run view --job "$id" --json status\ndone',
        'while IFS=$\'\\t\' read -r name id; do echo "$name"; gh api "repos/o/r/check-runs/${id}"; done < jobs.tsv',
        "while IFS= read -r r; do gh run view $r --json status; gh run view $r --json jobs; done < runs",
        "for r in 7 8; do gh run view $r --json status; gh run view $r --json jobs; done",
        f"for r in 7 8; do gh api repos/o/r/actions/runs/$r/jobs --jq '.jobs[].id' | {JOB_PASS}; done",
        "while read r; do for f in status jobs; do gh run view $r --json $f; done; done < runs",
        "while read r; do echo \"$(gh run view $r --json status --jq '(.status)')\"; gh pr checks $r; done < runs",
        "bash -lc 'while read p; do gh pr checks $p; done < prs'",
    ],
)
@pytest.mark.parametrize("name", [NAME, "expert@abc123-0001"])
def test_a_worker_keeps_a_pass_that_reads_each_item_once_and_never_waits(
    worker: object, monkeypatch: pytest.MonkeyPatch, command: str, name: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    nudge.check_github_watch(_bash(command))


@pytest.mark.feature("swarm-worker-check-polling-refused")
@pytest.mark.parametrize(
    "command",
    [
        "while read r; do gh run view $r --json status; sleep 5; done < runs",
        "while read -t 30 r; do gh run view $r --json status; done < runs",
        "while sleep 30; do echo 7; done | while read r; do gh run view $r --json status; done",
        "while read r; do gh run view 7 --json status; done < runs",
        "while read r; do gh run view $r --json status; gh run view $r --json status; done < runs",
        "while read r; do gh pr checks $r; echo \"$(gh run view 7 --json status --jq '(.status)')\"; done < runs",
        "while read r; do for i in 1 2 3; do gh run view $r --json status; done; done < runs",
        "until read r; do gh run view $r --json status; done",
        "while true; do gh pr checks 7; done",
        f"while true; do echo done; {JOB_IDS} | {JOB_PASS}; done",
        f"for i in 1 2 3; do echo $i; {JOB_IDS} | {JOB_PASS}; done",
        f"for i in 1 2 3; do {JOB_IDS} | {JOB_PASS}; sleep 30; done",
        f"for ((;;)); do {JOB_IDS} | {JOB_PASS}; done",
    ],
)
def test_a_worker_cannot_wait_or_read_one_run_again_in_a_loop_over_read_items(worker: object, command: str) -> None:
    with pytest.raises(hook_manager.BlockAction, match="polls what the swarm already waits on"):
        nudge.check_github_watch(_bash(command))


POLLS = ["while true; do gh pr checks 7; sleep 30; done", "for i in 1 2 3; do gh pr checks 7; sleep 30; done"]


@pytest.mark.feature("swarm-worker-check-polling-refused")
@pytest.mark.parametrize("poll", POLLS)
@pytest.mark.parametrize(
    "command",
    [
        "agentihooks msg reply 5 'POLL'",
        "agentihooks msg send master@s 'POLL' --channel watch",
        'agentihooks msg reply 5 "POLL was refused" 2>&1 | tail -1',
        "agentihooks msg reply 5 \"$(cat <<'E'\nPOLL\nE\n)\"",
        "TEXT='POLL'; agentihooks msg reply 5 \"$TEXT\"",
        "git commit -m $'Refuse this:\\n' -m 'POLL'",
        "gh pr checks 7; echo 'POLL'; bash build.sh",
        "cat > page.md <<'E'\nPOLL\nE\ntail -1 page.md",
        'cat > page.md <<"E"\nPOLL\nE',
        "cat > page.md <<'E'\nIt ran `POLL` and $(POLL)\nE",
        "cat > page.md <<E\n$(date)\nPOLL\nE",
        "cat > page.md <<'E' && bash build.sh\nPOLL\nE",
        "python3 - <<'E'\nseen = ['POLL']\nE",
    ],
)
def test_a_worker_keeps_a_command_that_only_quotes_a_loop(worker: object, command: str, poll: str) -> None:
    nudge.check_github_watch(_bash(command.replace("POLL", poll)))


@pytest.mark.feature("swarm-worker-check-polling-refused")
@pytest.mark.parametrize("poll", POLLS)
@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'POLL'",
        'timeout 900 /bin/bash -lc "POLL"',
        "sh -c 'POLL'",
        "$SHELL -c 'POLL'",
        "docker exec box sh -c 'POLL'",
        "nohup watch 'POLL'",
        "trap 'POLL' EXIT",
        "eval 'POLL'",
        'ssh host "POLL"',
        "bash <<< 'POLL'",
        ". <(echo 'POLL')",
        "echo 'POLL' | sh",
        "echo 'POLL' > /dev/stdout | tee log | ssh host bash",
        "bash <<'E'\nPOLL\nE",
        "ssh host <<'E'\nPOLL\nE",
        "cat <<'E' | sh\nPOLL\nE",
        "bash -c \"$(cat <<'E'\nPOLL\nE\n)\"",
        "TEXT='POLL'; eval \"$TEXT\"",
        "for text in 'POLL'; do bash -c \"$text\"; done",
        "cat > poll.sh <<'E'\nPOLL\nE\nbash poll.sh",
        "cat <<'E' > poll.sh\nPOLL\nE\nnohup bash poll.sh &",
        "cat > ./poll.sh <<'E' && chmod +x poll.sh && ./poll.sh\nPOLL\nE",
        'agentihooks msg reply 5 "$(POLL)"',
        'agentihooks msg reply 5 "`POLL`"',
        "cat > page.md <<E\n$(POLL)\nE",
        "cat > page.md <<E\n$(date) `POLL`\nE",
        "echo 'done with one' && POLL",
        'await tools.exec_command({cmd:"POLL"});',
    ],
)
def test_a_worker_cannot_hand_a_loop_to_whatever_runs_it(worker: object, command: str, poll: str) -> None:
    with pytest.raises(hook_manager.BlockAction, match="polls what the swarm already waits on"):
        nudge.check_github_watch(_bash(command.replace("POLL", poll)))


@pytest.mark.parametrize("tool_input", [{}, {"command": ""}, {"command": None, "cmd": ""}])
def test_empty_monitor_commands_are_allowed(worker, tool_input):
    assert nudge.check_github_watch({"tool_name": "Monitor", "tool_input": tool_input}) is None


@pytest.mark.parametrize(
    "command",
    [
        "gh run view 123",
        "gh run view 123 -R owner/repo --exit-status",
        "gh -R owner/repo run view 123 --verbose",
        "gh --repo=owner/repo run view 123",
        "cd repo && /usr/bin/gh run view 123 | tail -n 5",
        "bash -lc 'gh run view 123'",
        "env X=1 gh run view 123",
        "time gh run view 123",
    ],
)
@pytest.mark.parametrize("name", [NAME, "ci@abc123-0001", "master@abc123-0001"])
def test_a_full_run_view_is_refused_to_every_swarm_agent(worker, monkeypatch, capsys, command, name):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    with pytest.raises(hook_manager.BlockAction, match="one REST call per job") as blocked:
        _pre(capsys, _bash(command))
    assert str(blocked.value) == (
        "gh run view without --json, --log, --log-failed or --job reads the annotations of every job, "
        "one REST call per job, from the shared GitHub hourly quota. "
        "Ask for what you need: gh run view <id> --json status,conclusion,jobs, --log-failed, or --job <job id>."
    )


@pytest.mark.parametrize(
    "command",
    [
        "gh run view 123 --json status,conclusion",
        "gh run view 123 --json=jobs",
        "gh run view 123 --log",
        "gh run view 123 --log-failed",
        "gh run view 123 --job 456",
        "gh run view --job=456",
        "gh run view 123 -j 456",
        "gh run view 123 -j456",
        "gh run view 123 --web",
        "gh run view 123 -w",
        "gh -R owner/repo run view 123 --json status",
        "gh run list -L 5",
        "echo gh run view 123",
    ],
)
def test_a_narrow_run_view_is_allowed(worker, capsys, command):
    _pre(capsys, _bash(command))


@pytest.mark.parametrize("missing", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME"])
def test_a_full_run_view_outside_the_swarm_is_allowed(worker, monkeypatch, capsys, missing):
    monkeypatch.delenv(missing)
    _pre(capsys, _bash("gh run view 123"))


def test_a_monitor_cannot_start_a_full_run_view(worker):
    with pytest.raises(hook_manager.BlockAction, match="one REST call per job"):
        nudge.check_github_watch({"tool_name": "Monitor", "tool_input": {"command": "gh run view 123"}})


WAITED = "https://github.com/o/r/actions/runs/123"


LOG_LOOKUPS = [
    "gh run view 123 --json jobs --jq '.jobs[]|select(.conclusion==\"failure\")|.databaseId'",
    "gh api repos/o/r/actions/runs/123/jobs --jq '.jobs[]|[.id,.name]|@tsv'",
    "gh run view 123 --json status; gh run view 123 --log-failed",
    "gh run view 123 --json status; gh run view 123 --log=true",
    "gh run view 123 --json status; gh api repos/o/r/actions/jobs/9/logs | tail -5",
]


@pytest.fixture
def run_waiter(worker: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The worker holding a checks wait on run 123 with run 456 next, and a gate log of its own."""
    monkeypatch.setattr(log, "swarm_home", lambda: tmp_path)
    on = {"kind": "checks", "target": WAITED, "next": [WAITED.replace("123", "456")]}
    idle.declare_wait(worker, "rig", NAME, 10**15, "proofs", 1, on=on)
    return worker


@pytest.mark.feature("waited-run-read-logged")
@pytest.mark.parametrize(
    ("command", "number"),
    [
        ("gh run view 123 --json status,conclusion", "123"),
        ("cd ~/x && gh -R o/r run view 456 --json status | jq .", "456"),
        ("gh api repos/o/r/actions/runs/123 --jq .status", "123"),
        ("gh api repos/o/r/actions/runs/123/jobs?per_page=100", "123"),
        ("for r in 789 123; do gh run view $r -R o/r --json status & done; wait", "123"),
        ("for run in 789 456\ndo gh api repos/o/r/actions/runs/${run}/jobs; done", "456"),
        ("gh api repos/o/logs/actions/runs/123 --jq .status", "123"),
        ("gh api repos/o/r/actions/runs/123 --jq '.jobs_url, .id'", "123"),
        ("gh run view 123 --json databaseId,jobs --jq '.databaseId,(.jobs[]|.name)'", "123"),
        ("for r in o/r; do for run in 123 789; do gh run view $run -R $r --json status; done; done", "123"),
    ],
)
def test_a_status_read_of_a_run_the_agent_waits_on_is_logged_and_allowed(
    run_waiter: Any, capsys: pytest.CaptureFixture[str], command: str, number: str
) -> None:
    _pre(capsys, _bash(command))
    rows = [row for row in log.recent("rig") if row["gate"] == "waited-run-read"]
    assert [{key: row[key] for key in ("kind", "agent", "task", "tool", "reason")} for row in rows] == [
        {
            "kind": "observe",
            "agent": NAME,
            "task": "t7",
            "tool": "Bash",
            "reason": f"read the status of run {number}, which its own declared wait covers",
        }
    ]


@pytest.mark.feature("waited-run-read-logged")
def test_the_row_of_an_agent_without_a_task_names_no_task(run_waiter: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK")
    nudge.check_github_watch(_bash("gh run view 123 --json status"))
    assert [row["task"] for row in log.recent("rig")] == [""]


@pytest.mark.feature("waited-run-read-logged")
@pytest.mark.parametrize(
    "command",
    [
        "gh run view 1234 --json status",
        "gh run view 123 --log-failed",
        "gh run list -L 5",
        "gh pr checks 123",
        "gh api repos/o/r/actions/runs/1234",
        "echo gh run view 123",
        "ls 123",
        "for r in 123 456; do gh run view $r --log-failed; done",
        "for r in 123 456; do echo $r; done; gh run view 789 --json status",
        "for r in 12; do gh run view $r3 --json status; done",
        "echo r in 123; gh run view $r --json status",
        "for 'r(' in 123; do gh run view 789 --json status; done",
        *LOG_LOOKUPS,
    ],
)
def test_a_read_of_anything_else_is_not_logged(run_waiter: Any, command: str) -> None:
    nudge.check_github_watch(_bash(command))
    assert log.recent("rig") == []


@pytest.mark.feature("waited-run-read-logged")
def test_a_status_read_without_a_run_wait_is_not_logged(
    worker: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(log, "swarm_home", lambda: tmp_path)
    nudge.check_github_watch(_bash("gh run view 123 --json status"))
    _declare(worker)
    nudge.check_github_watch(_bash("gh run view 123 --json status"))
    assert log.recent("rig") == []


@pytest.mark.feature("waited-run-read-logged")
def test_a_status_read_while_the_wait_cannot_be_read_leaves_a_fail_open_row_per_run_and_is_allowed(
    run_waiter: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(slug: str, name: str) -> dict[str, Any] | None:
        raise ConnectionError("redis down")

    monkeypatch.setattr(nudge, "declared_wait", broken)
    _pre(capsys, _bash("for r in 123 789; do gh run view $r --json status; done"))
    assert [(row["gate"], row["kind"], row["agent"], row["reason"]) for row in log.recent("rig")] == [
        (
            "waited-run-read",
            "fail-open",
            NAME,
            f"read the status of run {number} while its own declared wait could not be read: redis down",
        )
        for number in ("123", "789")
    ]


@pytest.mark.feature("waited-run-read-logged")
def test_a_gate_log_that_cannot_be_written_never_stops_the_status_read(
    run_waiter: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(log, "append", full)
    nudge.check_github_watch(_bash("gh run view 123 --json status"))
    assert "waited run read not logged: disk full" in capsys.readouterr().err


COUNTED_LOOPS = [
    "for i in $(seq 1 60); do gh run view 789 --json status,conclusion; sleep 30; done",
    "for i in 1 2 3; do s=$(gh run view 789 --json status --jq .status); [[ $s == completed ]] && break; sleep 8; done",
    "for i in $(seq 40); do o=''; for r in 7 8; do o=\"$o $(gh run view $r --json status)\"; done; sleep 20; done; echo $o",
    "for _ in 1 2 3\ndo\n  gh pr checks 15184\n  sleep 30\ndone",
    "for ((i=0; i<60; i++)); do gh api repos/o/r/actions/runs/789 --jq .status; sleep 15; done",
    "cd ~/x && for i in {1..60}; do /bin/sleep 45; gh pr view 7 --json statusCheckRollup; done",
    "bash -lc 'for i in 1 2; do gh pr checks 7; sleep 60; done'",
    "if true; then for i in 1 2; do gh api repos/o/r/commits/abc/check-runs; sleep 60; done; fi",
    "for i in 1 2 3; do gh pr checks 7; timeout 40 sleep 30; done",
    "for ((;;)); do gh pr checks 7; nohup sleep 30; done",
    "for i in 1 2 3; do gh pr checks 7; echo $((i * 30)); sleep 30; done",
    "bash <<'E'\nfor i in 1 2 3; do gh pr checks 7; sleep 30; done\nE",
    "cat <<E | sh\nfor i in 1 2 3; do gh pr checks 7; sleep 30; done\nE",
    "for i in 1 2 3; do\ncat <<E > note\nround\nE\ngh pr checks 7; sleep 30; done",
    'for i in $(seq 1 55); do [ "$(gh api "repos/o/r/commits/$S/check-runs?check_name=a" --jq '
    '\'[.check_runs[]|select(.status=="completed")]|length\' 2>/dev/null || echo 0)" -gt 0 ] && break; sleep 30; done',
    "for i in 1 2 3; do [ \"$(gh run view 7 --json status --jq '(.status)')\" = completed ] && break; sleep 30; done",
]
RUN_LIST_LOOPS = [
    "for i in 1 2 3; do gh run list --branch b --json url; sleep 3; done",
    'for i in 1 2 3; do sleep 5; R=$(gh run list --branch b --json url --jq \'.[]|"\\(.url)"\'); [ -n "$R" ] && break; done',
    "for i in $(seq 9); do [ \"$(gh run list -L 1 --json status --jq '.[0]|(.status)')\" = completed ] && break; sleep 9; done",
    "for i in 1 2 3; do gh api 'repos/o/r/actions/workflows/ci.yml/runs?branch=b'; sleep 30; done",
    "for i in 1 2 3; do for r in $(gh run list --json databaseId --jq '.[].databaseId'); do echo $r; done; sleep 30; done",
]


@pytest.mark.feature("counted-check-loop-refused")
@pytest.mark.parametrize("command", COUNTED_LOOPS)
@pytest.mark.parametrize("name", [NAME, "ci@abc123-0001"])
def test_a_worker_cannot_repeat_a_check_read_in_a_counted_loop(
    worker: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, name: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    with pytest.raises(hook_manager.BlockAction, match="agentihooks swarm rig wait --on checks <pr url> or <run url>"):
        _pre(capsys, _bash(command))


@pytest.mark.feature("counted-check-loop-refused")
@pytest.mark.parametrize(
    "command",
    [
        "for r in 7 8; do gh run view $r --json status; done",
        "for r in 7 8; do gh run view $r --json status; sleep 2; done",
        "for r in 7 8; do gh api repos/o/r/actions/runs/${r}; sleep 2; done",
        "for i in 1 2 3; do gh pr checks $((100 + i)); sleep 5; done",
        "for ((p=7; p<9; p++)); do gh pr checks $p; sleep 2; done",
        "for i in 1 2 3; do gh run view 7 --log-failed; sleep 5; done",
        "for i in 1 2 3; do gh api repos/o/r/actions/runs/7/logs; sleep 5; done",
        "for i in 1 2 3; do pgrep build; sleep 3; done; gh run view 7 --json status",
        "sleep 60; gh run view 7 --json status",
        "for i in 1 2 3; do echo $i; done; sleep 5; for r in 7 8; do gh run view $r --json status; done",
        "echo done; gh run view 7 --json status; sleep 5\ndone",
        "cat > notes.md <<'E'\nfor i in 1 2 3; do gh pr checks 7; sleep 30; done\nE\ntail -1 notes.md",
        "python3 - <<E\nseen = ['for i in 1 2 3; do gh pr checks 7; sleep 30; done']\nE",
        "gh run list --branch b --json url",
        "sleep 5; gh run list --branch b --json url",
        "[ \"$(gh run view 7 --json status --jq '(.status)')\" = completed ] && echo done",
        "for b in x y; do gh run list --branch $b --json url; sleep 2; done",
        "for r in $(gh run list --json databaseId --jq '.[].databaseId'); do gh run view $r --json status; sleep 2; done",
        "for r in \"$(gh run list --json databaseId --jq '.[]|(.databaseId)')\"\ndo\n  gh run view $r --json status; sleep 2\ndone",
        "for r in $(gh api repos/o/r/commits/abc/check-runs --jq '.check_runs[].id'); do gh run view $r --json status; sleep 2; done",
        "for b in x y; do gh run list --branch b --json url; done",
        "for r in 7 8; do echo \"$(gh run view $r --json status --jq '(.status)')\"; sleep 2; done",
        "for i in 1 2 3; do echo \"$(gh run view 7 --log-failed | grep -c '(x)')\"; sleep 5; done",
        "for i in 1 2 3; do [ \"$(curl -s localhost:80/runs | grep -c '(ok)')\" = 1 ] && break; sleep 5; done",
        "for i in 1 2 3; do echo \"$(gh issue list --json title --jq '(.title)')\"; sleep 5; done",
        "cat > notes.md <<'E'\nfor i in 1 2 3; do gh run list --branch b; sleep 30; done\nE\ntail -1 notes.md",
    ],
)
def test_a_worker_keeps_a_pass_over_several_runs_and_other_for_loops(worker: Any, command: str) -> None:
    nudge.check_github_watch(_bash(command))


@pytest.mark.feature("counted-check-loop-refused")
@pytest.mark.parametrize("command", [COUNTED_LOOPS[0], COUNTED_LOOPS[-1], RUN_LIST_LOOPS[0]])
@pytest.mark.parametrize(
    ("key", "value"), [("AGENTIHOOKS_AGENT_NAME", "master@abc123-0001"), ("AGENTIHOOKS_SWARM", "")]
)
def test_the_master_and_sessions_outside_the_swarm_keep_a_counted_loop(
    worker: Any, monkeypatch: pytest.MonkeyPatch, key: str, value: str, command: str
) -> None:
    monkeypatch.setenv(key, value)
    nudge.check_github_watch(_bash(command))


@pytest.mark.feature("counted-check-loop-refused")
def test_the_registered_fresh_check_passes_only_for_a_guard_that_refuses_the_loop_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import counted_loops
    from scripts.swarm import fresh_proof

    def refuse(payload: dict[str, Any]) -> None:
        raise hook_manager.BlockAction("refused")

    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "master@abc123-0001")
    assert fresh_proof.CHECKS["counted-check-loop-refused"]() is True
    monkeypatch.setattr(nudge, "check_github_watch", refuse)
    assert counted_loops.refused() is False
    monkeypatch.setattr(nudge, "check_github_watch", lambda payload: None)
    assert counted_loops.refused() is False


@pytest.mark.feature("counted-check-loop-refused")
@pytest.mark.parametrize(
    ("reader", "blind"),
    [("_quoted_commands", []), ("_lists_runs", False), ("_reads_once", False), ("_reads_once", True)],
)
def test_the_registered_fresh_check_fails_for_a_guard_that_misses_one_loop_form(
    monkeypatch: pytest.MonkeyPatch, reader: str, blind: Any
) -> None:
    from scripts.feature_checks import counted_loops

    monkeypatch.setattr(nudge, reader, lambda text: blind)
    assert counted_loops.refused() is False


@pytest.mark.feature("counted-check-loop-refused")
@pytest.mark.parametrize("command", RUN_LIST_LOOPS)
@pytest.mark.parametrize("name", [NAME, "ci@abc123-0001"])
def test_a_worker_cannot_list_runs_in_a_counted_loop(
    worker: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str, name: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    with pytest.raises(hook_manager.BlockAction) as refusal:
        _pre(capsys, _bash(command))
    assert str(refusal.value) == (
        "A loop that lists runs asks GitHub again and again for one run. gh workflow run prints the link of the run it "
        "starts; after a push, read the link with a single gh run list. Then run agentihooks swarm rig wait --on checks "
        "<run url> and end the turn; the swarm ends the wait when the run finishes and tells you through the inbox."
    )


@pytest.fixture
def gate_log(worker: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """A worker with no declared wait and a gate log of its own."""
    monkeypatch.setattr(log, "swarm_home", lambda: tmp_path)
    return worker


SEATS = ["expert@abc123-0001", "slave@abc123-0002"]
WATCH_REFUSAL = (
    "Independent GitHub watches spend the shared GitHub hourly quota. "
    "Use agentihooks swarm rig wait --on checks <pr url> or <run url>. "
    "The swarm tick resolves these waits centrally."
)
LOOP_REFUSAL = (
    "A loop over GitHub check status polls what the swarm already waits on. "
    "Run agentihooks swarm rig wait --on checks <pr url> or <run url> and end the turn; "
    "the swarm ends the wait when the checks finish or turn red and tells you through the inbox. "
    "Single reads such as gh pr checks <pr> or gh run view <id> --log-failed stay allowed."
)
RUN_LIST_REFUSAL = (
    "A loop that lists runs asks GitHub again and again for one run. gh workflow run prints the link of the run it "
    "starts; after a push, read the link with a single gh run list. Then run agentihooks swarm rig wait --on checks "
    "<run url> and end the turn; the swarm ends the wait when the run finishes and tells you through the inbox."
)
SEAT_WAITS = [
    ("gh run watch 123", WATCH_REFUSAL),
    ("gh pr checks 456 --watch", WATCH_REFUSAL),
    (CHECK_LOOPS[0][1], LOOP_REFUSAL),
    (COUNTED_LOOPS[0], LOOP_REFUSAL),
    (RUN_LIST_LOOPS[0], RUN_LIST_REFUSAL),
]


@pytest.mark.feature("seat-github-wait-refused")
@pytest.mark.parametrize(("command", "refusal"), SEAT_WAITS)
@pytest.mark.parametrize("name", SEATS)
@pytest.mark.parametrize("caller", [{}, {"agent_id": "a1", "agent_type": "general-purpose"}])
@pytest.mark.parametrize("tool", ["Bash", "Monitor"])
def test_an_expert_or_slave_and_its_sub_agent_are_refused_a_github_wait_and_told_the_swarm_wait(
    worker: Any,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    refusal: str,
    name: str,
    caller: dict[str, str],
    tool: str,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    with pytest.raises(hook_manager.BlockAction) as blocked:
        nudge.check_github_watch({"tool_name": tool, "tool_input": {"command": command}, **caller})
    assert str(blocked.value) == refusal


@pytest.mark.feature("seat-github-wait-refused")
@pytest.mark.parametrize("name", SEATS)
@pytest.mark.parametrize(
    "command",
    [
        "gh run view 123 --json status",
        "gh pr checks 456",
        "echo 'gh run watch 123'",
        "for r in 7 8; do gh run view $r --json status; sleep 2; done",
        "while true; do gh run view 1 --log-failed; sleep 60; done",
        "until pgrep build; do sleep 5; done",
        "agentihooks swarm rig wait --on checks https://github.com/o/r/actions/runs/123",
    ],
)
def test_an_expert_or_slave_keeps_a_single_read_another_loop_and_the_swarm_wait(
    gate_log: Any, monkeypatch: pytest.MonkeyPatch, name: str, command: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    nudge.check_github_watch(_bash(command))
    assert log.recent("rig") == []


@pytest.mark.feature("seat-github-wait-refused")
@pytest.mark.parametrize("command", [command for command, _ in SEAT_WAITS])
@pytest.mark.parametrize(
    ("key", "value"), [("AGENTIHOOKS_AGENT_NAME", "master@abc123-0001"), ("AGENTIHOOKS_SWARM", "")]
)
def test_a_master_and_a_session_outside_the_swarm_keep_a_github_wait(
    gate_log: Any, monkeypatch: pytest.MonkeyPatch, key: str, value: str, command: str
) -> None:
    monkeypatch.setenv(key, value)
    nudge.check_github_watch(_bash(command))
    assert log.recent("rig") == []


@pytest.mark.feature("seat-github-wait-refused")
def test_the_registered_fresh_check_passes_only_for_a_guard_that_refuses_seats_and_leaves_masters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import counted_loops
    from scripts.swarm import fresh_proof

    def refuse(payload: dict[str, Any]) -> None:
        raise hook_manager.BlockAction("refused")

    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@abc123-0001")
    assert fresh_proof.CHECKS["seat-github-wait-refused"]() is True
    monkeypatch.setattr(nudge, "check_github_watch", refuse)
    assert counted_loops.seats_refused() is False
    monkeypatch.setattr(nudge, "check_github_watch", lambda payload: None)
    assert counted_loops.seats_refused() is False


RUNS_READ = "for r in 7 8; do gh api repos/o/r/actions/runs/$r --jq .status; done"
UNTIL_BOTH = f'until [ "$({RUNS_READ} | grep -c completed)" = 2 ]; do sleep 30; done'
NESTED_LOOPS = [
    UNTIL_BOTH,
    f"timeout 900 bash -c '{UNTIL_BOTH}'; gh run view 7 --json conclusion",
    f'while [ "$({RUNS_READ} | grep -c completed)" != 2 ]\ndo\n  sleep 30\ndone',
    "until [ \"$(gh run view 7 --json status --jq '(.status)')\" = completed ]; do sleep 30; done",
    'while true; do s="$(gh run view 7 --json jobs --jq \'.jobs[] | select(.name == "x") | .status\')"; '
    '[ "$s" = completed ] && break; sleep 30; done',
]


@pytest.mark.feature("nested-check-loop-logged")
@pytest.mark.parametrize("command", NESTED_LOOPS)
@pytest.mark.parametrize("name", [NAME, "ci@abc123-0001", *SEATS])
@pytest.mark.parametrize("tool", ["Bash", "Monitor"])
def test_a_loop_whose_check_read_is_nested_runs_and_leaves_one_row_that_names_the_swarm_wait(
    gate_log: Any, monkeypatch: pytest.MonkeyPatch, command: str, name: str, tool: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    nudge.check_github_watch({"tool_name": tool, "tool_input": {"command": command}})
    [row] = log.recent("rig")
    seen = {key: row[key] for key in ("gate", "kind", "agent", "task", "tool", "reason")}
    assert seen == {
        "gate": "nested-check-loop",
        "kind": "observe",
        "agent": name,
        "task": "t7",
        "tool": tool,
        "reason": LOOP_REFUSAL,
    }


@pytest.mark.feature("nested-check-loop-logged")
@pytest.mark.parametrize(
    "command",
    [
        "gh run view 7 --json status --jq '(.status)'",
        RUNS_READ,
        "gh run list --json databaseId --jq '.[].databaseId' | while read r; do "
        'echo "$r $(gh run view $r --json jobs --jq \'.jobs[] | select(.name == "x") | .conclusion\')"; done',
        "read a b < <(gh run list --json databaseId --jq '.[].databaseId' | while read r; do "
        'echo "$r $(gh run view $r --json jobs --jq \'.jobs[] | select(.name == "x") | .databaseId\')"; done)',
        "until [ \"$(gh api repos/o/r/actions/runs/7/logs | grep -c '(ok)')\" = 1 ]; do sleep 30; done",
        "until [ \"$(gh run view 7 --log-failed | grep -c '(ok)')\" = 1 ]; do sleep 30; done",
        'until [ "$(for p in 1 2; do curl -s localhost/$p; done | grep -c up)" = 2 ]; do sleep 5; done',
        f"agentihooks msg reply 5 '{NESTED_LOOPS[3].replace(chr(39), '')}'",
    ],
)
def test_a_single_read_a_pass_a_log_read_and_other_loops_leave_no_row(gate_log: Any, command: str) -> None:
    nudge.check_github_watch(_bash(command))
    assert log.recent("rig") == []


@pytest.mark.feature("nested-check-loop-logged")
@pytest.mark.parametrize("command", [CHECK_LOOPS[0][1], COUNTED_LOOPS[0], RUN_LIST_LOOPS[0]])
def test_a_loop_the_guard_refuses_stays_refused_and_leaves_no_row(gate_log: Any, command: str) -> None:
    with pytest.raises(hook_manager.BlockAction):
        nudge.check_github_watch(_bash(command))
    assert log.recent("rig") == []


QUOTED_READ = '$(gh run view 7 --json status --jq "(.status)")'


@pytest.mark.feature("nested-check-loop-logged")
@pytest.mark.parametrize("head", ["while true", "until pgrep build", "for i in 1 2 3"])
@pytest.mark.parametrize("text", [f"echo '{QUOTED_READ}'", f": # later: {QUOTED_READ}\n"])
def test_a_loop_that_holds_a_github_read_only_as_text_is_neither_refused_nor_logged(
    gate_log: Any, head: str, text: str
) -> None:
    nudge.check_github_watch(_bash(f"{head}; do {text}; sleep 5; done".replace("\n;", "\n")))
    assert log.recent("rig") == []


@pytest.mark.feature("nested-check-loop-logged")
def test_a_loop_that_hands_the_read_to_a_shell_in_single_quotes_still_leaves_a_row(gate_log: Any) -> None:
    nudge.check_github_watch(_bash(f"while true; do bash -c 's=\"{QUOTED_READ}\"; echo $s'; sleep 5; done"))
    assert [row["gate"] for row in log.recent("rig")] == ["nested-check-loop"]


@pytest.mark.feature("counted-check-loop-refused")
def test_a_counted_loop_that_hands_the_read_to_a_shell_in_single_quotes_stays_refused(gate_log: Any) -> None:
    with pytest.raises(hook_manager.BlockAction, match="A loop over GitHub check status"):
        nudge.check_github_watch(_bash(f"for i in 1 2; do bash -c 's=\"{QUOTED_READ}\"; echo $s'; sleep 5; done"))


@pytest.mark.feature("nested-check-loop-logged")
@pytest.mark.parametrize("command", NESTED_LOOPS)
@pytest.mark.parametrize(
    ("key", "value"), [("AGENTIHOOKS_AGENT_NAME", "master@abc123-0001"), ("AGENTIHOOKS_SWARM", "")]
)
def test_a_master_and_a_session_outside_the_swarm_leave_no_row_for_a_nested_loop(
    gate_log: Any, monkeypatch: pytest.MonkeyPatch, key: str, value: str, command: str
) -> None:
    monkeypatch.setenv(key, value)
    nudge.check_github_watch(_bash(command))
    assert log.recent("rig") == []


@pytest.mark.feature("nested-check-loop-logged")
def test_a_gate_log_that_cannot_be_written_never_stops_the_nested_loop(
    gate_log: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(log, "append", full)
    nudge.check_github_watch(_bash(UNTIL_BOTH))
    assert "nested loop over GitHub not logged: disk full" in capsys.readouterr().err


@pytest.mark.feature("waited-run-read-told")
@pytest.mark.parametrize(
    ("command", "runs"),
    [
        ("gh run view 123 --json status,conclusion", "run 123"),
        ("sleep 100; gh run view 123 --json databaseId,status", "run 123"),
        ("for r in 456 789 123; do gh run view $r --json status; done", "run 123, 456"),
    ],
)
def test_a_worker_that_reads_a_run_its_wait_covers_is_told_the_wait_ends_by_itself(
    run_waiter: Any, capsys: pytest.CaptureFixture[str], command: str, runs: str
) -> None:
    told = _pre(capsys, _bash(command))
    assert f"Your open checks wait already covers {runs}." in told
    assert "end the turn" in told


@pytest.mark.feature("waited-run-read-told")
def test_a_codex_command_that_reads_a_covered_run_is_told(run_waiter: Any) -> None:
    told = nudge.nudge({"tool_name": "Bash", "tool_input": {"cmd": "gh run view 123 --json status"}})
    assert told == (
        "=== SWARM WAIT ===\nYour open checks wait already covers run 123. It ends by itself when the run finishes or "
        "turns red, and your inbox then names the result and the failed jobs, so read no status of it meanwhile: do "
        "other work of your task or end the turn."
    )


@pytest.mark.feature("waited-run-read-told")
def test_a_tool_that_runs_no_shell_command_is_not_told(run_waiter: Any) -> None:
    assert nudge.nudge({"tool_name": "Write", "tool_input": {"command": "gh run view 123 --json status"}}) == ""


@pytest.mark.feature("waited-run-read-told")
@pytest.mark.parametrize(
    "command", ["gh run view 789 --json status", "gh run view 123 --log-failed", "ls", *LOG_LOOKUPS]
)
def test_a_read_the_wait_does_not_answer_is_not_told(run_waiter: Any, command: str) -> None:
    assert nudge.nudge(_bash(command)) == ""


@pytest.mark.feature("waited-run-read-told")
def test_a_status_read_without_a_run_wait_is_not_told(worker: Any) -> None:
    assert nudge.nudge(_bash("gh run view 123 --json status")) == ""
    _declare(worker)
    assert nudge.nudge(_bash("gh run view 123 --json status")) == ""


@pytest.mark.feature("waited-run-read-told")
def test_a_command_that_cannot_be_split_is_not_told(run_waiter: Any) -> None:
    assert nudge.nudge(_bash("gh run view 123 --json 'status")) == ""
