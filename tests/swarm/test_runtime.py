import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm.reaper import Outcome
from scripts.swarm.runtime import PLAN_MODE, HerdrRuntime, codex_plan_mode
from scripts.swarm.store import AgentRecord, SwarmConfig
from tests.swarm.profile_fixture import validated


def test_spawn_hands_init_agent_the_swarm_lane_and_task(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    seen = {}

    def run(argv, **kwargs):
        seen["env"] = kwargs.get("env")
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "open"))
    config = SimpleNamespace(
        slug="swarm-buildout",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="delegate",
    )
    runtime.spawn(config, "eng", "swarm-buildout-eng-4", {"id": "t4", "title": "x"})
    assert seen["env"]["AGENTIHOOKS_SWARM"] == "swarm-buildout"
    assert seen["env"]["AGENTIHOOKS_SWARM_LANE"] == "eng"
    assert seen["env"]["AGENTIHOOKS_SWARM_TASK"] == "t4"


@pytest.mark.feature("stored-login-launch-deadline")
@pytest.mark.parametrize(
    "name,agent,route,route_timeout",
    [
        ("master@fixture", "claude", "claude-ai", 90),
        ("master-2@fixture", "claude", "claude-ai", 90),
        ("slave@fixture", "claude", "claude-ai", 90),
        ("engineer@fixture", "claude", "worker", 90),
        ("master@fixture", "codex", "worker", 30),
        ("master@fixture", "claude", "master-login", 90),
        ("master@fixture", "codex", "master-login", 30),
    ],
)
def test_stored_login_launch_keeps_five_minutes_and_its_route_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    agent: str,
    route: str,
    route_timeout: int,
) -> None:
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        seen.update(argv=argv, timeout=kwargs["timeout"])
        return SimpleNamespace(
            returncode=0, stdout=validated(argv, "status=started\\nroute_status=routed\\n"), stderr=""
        )

    runtime = HerdrRuntime(home=tmp_path, run=run)
    monkeypatch.setattr(runtime, "conversations", lambda: {})
    config = SimpleNamespace(
        slug="fixture", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate"
    )
    argv = runtime._argv(config, name, agent, "opening", "master", "master")
    runtime._launch(config, "master", "master", name, [*argv, "--", "--route", route])
    assert float(seen["argv"][seen["argv"].index("--route-timeout") + 1]) == route_timeout
    assert seen["timeout"] == 300


def test_spawn_stamps_the_launch_start_before_init_agent_runs(tmp_path, monkeypatch):
    clock = iter([5_000.0, 9_000.0])
    monkeypatch.setattr("scripts.swarm.runtime.time", SimpleNamespace(time=lambda: next(clock), sleep=lambda _: None))

    def run(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("codex", "open"))
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="delegate",
    )
    placed = runtime.spawn(config, "eng", "sw-eng-1", {"id": "t1", "title": "x"})
    assert placed.launched_at == 5_000_000


def test_spawn_records_each_launch_step_and_the_host_load(tmp_path, monkeypatch):
    clock = iter([5_000.0, 9_000.0])
    loads = iter([(7.25, 6.5, 5.0), (12.0, 8.0, 6.0)])
    monkeypatch.setattr("scripts.swarm.runtime.time", SimpleNamespace(time=lambda: next(clock), sleep=lambda _: None))
    monkeypatch.setattr("scripts.swarm.runtime.os.getloadavg", lambda: next(loads))
    out = "status=started\nlauncher_at=5001000\nroute_status=routed\nharness_at=5004000\n"

    def run(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout=validated(argv, out), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("codex", "open"))
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="delegate",
    )
    placed = runtime.spawn(config, "eng", "sw-eng-1", {"id": "t1", "title": "x"})
    assert placed.launch_timings == {
        "launched_at": 5_000_000,
        "launcher_at": 5_001_000,
        "harness_at": 5_004_000,
        "returned_at": 9_000_000,
        "load_at_launch": [7.25, 6.5, 5.0],
        "load_at_return": [12.0, 8.0, 6.0],
    }


@pytest.mark.parametrize(
    ("lanes", "task", "profile"),
    [
        ({}, {"profile": "frontend"}, "frontend"),
        ({"eng": {"profile": "qa"}}, {"profile": "frontend"}, "frontend"),
        ({"eng": {"profile": "qa"}}, {"profile": ""}, "qa"),
        ({}, {}, "engineer"),
    ],
)
def test_a_task_profile_wins_over_the_lane_profile_at_spawn(tmp_path, lanes, task, profile):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "open"))
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes=lanes,
        autonomy="delegate",
    )
    runtime.spawn(config, "eng", "sw-eng-1", {"id": "t1", "title": "x", **task})
    argv = seen["argv"]
    assert argv[argv.index("--profile") + 1] == profile


def test_status_and_nudge_in_a_long_named_swarm_reach_the_engineer_not_the_master(tmp_path):
    calls = []
    runtime = HerdrRuntime(home=tmp_path, herdr=lambda args: calls.append(args) or {"agent_status": "idle"})
    slug = "okay-we-re-going-to-mossy-rabin-2026-10-05"
    eng, master = AgentRecord(f"{slug}-eng-4", "eng", "t"), AgentRecord(f"{slug}-master-1", "master", "")
    runtime.status(eng), runtime.nudge(eng, "wake"), runtime.status(master), runtime.nudge(master, "wake")
    assert [c[:2] for c in calls] == [["agent", "get"], ["agent", "prompt"]] * 2
    assert calls[0][2] == calls[1][2] != calls[2][2] == calls[3][2]
    assert calls[0][2].endswith("-eng-4")


def test_status_and_nudge_address_the_agents_own_pane_id(tmp_path):
    herdr = NamedPanes(
        {"w:p9": {"name": "engineer@a1b2c3-0001", "agent_status": "idle"}, "w:p1": {"name": "engineer@a1b2c3-0001"}}
    )
    prompts = []
    runtime = HerdrRuntime(
        home=tmp_path,
        herdr=lambda args: prompts.append(args) or {} if args[:2] == ["agent", "prompt"] else herdr(args),
    )
    eng = AgentRecord("engineer@a1b2c3-0001", "eng", "t", pane_id="w:p9")
    assert runtime.status(eng) == "idle"
    runtime.nudge(eng, "wake")
    assert prompts == [["agent", "prompt", "w:p9", "[swarm delivery] wake"]]


def test_a_delivered_nudge_reports_no_failure(tmp_path):
    runtime = HerdrRuntime(home=tmp_path, herdr=lambda args: {})
    assert runtime.nudge(AgentRecord("engineer@a1b2c3-0001", "eng", "t", pane_id="w:p9"), "wake") is None


@pytest.mark.parametrize(
    ("error", "reason"),
    [(RuntimeError("agent_not_found"), "agent_not_found"), (TimeoutError(), "TimeoutError")],
)
def test_a_nudge_herdr_fails_to_deliver_returns_the_failure(tmp_path, error, reason):
    def herdr(args):
        raise error

    runtime = HerdrRuntime(home=tmp_path, herdr=herdr)
    assert runtime.nudge(AgentRecord("engineer@a1b2c3-0001", "eng", "t", pane_id="w:p9"), "wake") == reason


class NamedPanes:
    def __init__(self, panes):
        self.panes, self.renamed = panes, []

    def __call__(self, args):
        if args[:2] == ["agent", "rename"]:
            self.panes[args[2]]["name"] = args[3]
            self.renamed.append(args[2:])
            return {}
        target = args[2]
        for pane_id, pane in self.panes.items():
            if target in (pane_id, pane.get("name")):
                return {"agent": {**pane, "pane_id": pane_id}}
        raise RuntimeError("agent_not_found")


def test_status_names_a_running_pane_spawned_without_its_herdr_name(tmp_path):
    from scripts.swarm.runtime import herdr_target

    slug = "okay-we-re-going-to-mossy-rabin-2026-10-05"
    herdr = NamedPanes(
        {
            "w:p1": {"name": slug[:32], "agent_status": "idle"},
            "w:p4": {"agent_status": "working", "agent_session": {"kind": "id", "value": "c3"}},
            "w:p5": {"name": "someone-else", "agent_status": "idle"},
            "w:p6": {"name": "okay", "agent_status": "idle"},
            "w:p7": {"agent_status": "idle", "agent_session": {"kind": "id", "value": "other"}},
        }
    )
    runtime = HerdrRuntime(home=tmp_path, herdr=herdr)

    def agent(seat, pane, conversation=""):
        return SimpleNamespace(
            name=f"{slug}-{seat}",
            pane_id=pane,
            conversation_id=conversation,
            runtime_backend="local",
            runtime_target={},
            hive="",
        )

    assert runtime.status(agent("eng-3", "w:p4", "c3")) == "working"
    assert runtime.status(agent("master-1", "w:p1")) == "idle"
    assert runtime.status(agent("eng-4", "w:p5")) == "unknown"
    assert runtime.status(agent("eng-5", "w:p6")) == "unknown"
    assert runtime.status(agent("eng-6", "w:p7", "c6")) == "unknown"
    assert herdr.renamed == [
        ["w:p4", herdr_target(f"{slug}-eng-3")],
        ["w:p1", herdr_target(f"{slug}-master-1")],
    ]


def test_a_pane_already_carrying_its_herdr_name_is_not_renamed(tmp_path):
    herdr = NamedPanes({"w:p1": {"name": "master-a1b2c3-0001", "agent_status": "idle"}})
    runtime = HerdrRuntime(home=tmp_path, herdr=herdr)
    agent = SimpleNamespace(
        name="master@a1b2c3-0001", pane_id="w:p1", conversation_id="", runtime_backend="local", runtime_target={}
    )
    assert runtime.name_pane(agent) is False
    assert herdr.renamed == []


def test_spawn_records_the_model_and_effort_init_agent_launched_with(tmp_path):
    out = "status=started\nroute_status=routed\npane_id=w1:p2\naccount=a\nmodel=opus\neffort=high\n"
    runtime = HerdrRuntime(
        home=tmp_path,
        run=lambda argv, **kw: SimpleNamespace(returncode=0, stdout=validated(argv, out), stderr=""),
        choose=lambda *_: ("claude", "open"),
    )
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="delegate",
    )
    placed = runtime.spawn(config, "eng", "engineer@a1b2c3-0001", {"id": "t1", "title": "x"})
    assert (placed.model, placed.effort) == ("opus", "high")


def test_a_codex_spawn_records_the_model_and_effort_init_agent_launched_with(tmp_path):
    out = "status=started\nroute_status=routed\npane_id=w1:p2\nagent=codex\nmodel=gpt-6.1-sol\neffort=high\n"
    runtime = HerdrRuntime(
        home=tmp_path,
        run=lambda argv, **kw: SimpleNamespace(returncode=0, stdout=validated(argv, out), stderr=""),
        choose=lambda *_: ("codex", "open"),
    )
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="delegate",
    )
    placed = runtime.spawn(config, "eng", "engineer@a1b2c3-0001", {"id": "t1", "title": "x"})
    assert (placed.harness, placed.model, placed.effort) == ("codex", "gpt-6.1-sol", "high")


def _spawn_env(tmp_path, monkeypatch, task=None, **config):
    monkeypatch.delenv("AGENTIHOOKS_COMPACT_LIMIT", raising=False)
    seen = {}

    def run(argv, **kwargs):
        seen["env"] = kwargs.get("env")
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "open"))
    runtime.spawn(
        SimpleNamespace(
            slug="sw",
            code="a1b2c3",
            lanes={},
            **{"repo": str(tmp_path), "autonomy": "delegate", **config},
        ),
        "eng",
        "engineer@a1b2c3-0001",
        task or {"id": "t1", "title": "x"},
    )
    return seen["env"]


def test_spawn_hands_init_agent_the_swarm_compact_limit(tmp_path, monkeypatch):
    assert _spawn_env(tmp_path, monkeypatch, compact_limit=40)["AGENTIHOOKS_COMPACT_LIMIT"] == "40"


def test_spawn_without_a_swarm_compact_limit_leaves_the_default(tmp_path, monkeypatch):
    assert "AGENTIHOOKS_COMPACT_LIMIT" not in _spawn_env(tmp_path, monkeypatch, compact_limit=0)


def test_spawn_hands_agents_the_local_checkout_of_the_swarm_repo(tmp_path, monkeypatch):
    from scripts.hive import daemon

    monkeypatch.setattr(daemon, "local_checkout", lambda repo: f"/hive/dev/{repo.rsplit('/', 1)[-1]}")
    spawned = _spawn_env(tmp_path, monkeypatch, compact_limit=0, repo="github.com/the-cloud-clockwork/agentihooks")
    assert spawned["AGENTIHOOKS_SWARM_REPO"] == "/hive/dev/agentihooks"


def test_spawn_marks_the_launch_as_the_tick_s_own(tmp_path, monkeypatch):
    assert _spawn_env(tmp_path, monkeypatch, compact_limit=0)["AGENTIHOOKS_SWARM_SPAWN"] == "1"


def test_spawn_hands_each_agent_its_own_ledger_token_and_never_the_server_secret(tmp_path, monkeypatch):
    from scripts.swarm_ledger.ledger_authority import agent_token

    monkeypatch.setenv("SWARM_SECRET", "seed-one")
    monkeypatch.setenv("AGENTIHOOKS_LEDGER_AGENT_TOKEN", "the-tick-s-own")
    env = _spawn_env(tmp_path, monkeypatch, compact_limit=0)
    assert env["AGENTIHOOKS_LEDGER_AGENT_TOKEN"] == agent_token("seed-one", "sw", "engineer@a1b2c3-0001")
    assert "SWARM_SECRET" not in env


def test_spawn_without_the_server_secret_never_passes_on_the_tick_s_token(tmp_path, monkeypatch):
    monkeypatch.delenv("SWARM_SECRET", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_LEDGER_AGENT_TOKEN", "the-tick-s-own")
    env = _spawn_env(tmp_path, monkeypatch, compact_limit=0)
    assert "AGENTIHOOKS_LEDGER_AGENT_TOKEN" not in env and "SWARM_SECRET" not in env


def test_spawn_names_the_predecessor_conversation_of_an_attached_transfer(tmp_path, monkeypatch):
    task = {"id": "t1", "title": "x", "transfer": {"id": "x1"}, "handoff_envelope": {"conversation_id": "sess-old"}}
    env = _spawn_env(tmp_path, monkeypatch, task=task, compact_limit=0)
    assert env["AGENTIHOOKS_PREDECESSOR_SESSION"] == "sess-old"


@pytest.mark.parametrize(
    "extra",
    [
        {"handoff_envelope": {"conversation_id": "sess-old"}},
        {"transfer": {"id": "x1"}, "handoff_envelope": {"conversation_id": "unknown"}},
        {"transfer": {"id": "x1"}},
    ],
)
def test_spawn_without_a_known_predecessor_names_none(tmp_path, monkeypatch, extra):
    monkeypatch.setenv("AGENTIHOOKS_PREDECESSOR_SESSION", "sess-inherited")
    env = _spawn_env(tmp_path, monkeypatch, task={"id": "t1", "title": "x", **extra}, compact_limit=0)
    assert "AGENTIHOOKS_PREDECESSOR_SESSION" not in env


def _spawn_seen(tmp_path, lanes, lane="eng", config=None):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    def choose(requested, environ):
        seen["requested"] = requested
        return requested or "claude", "requested" if requested else "priority"

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=choose)
    config = config or SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes=lanes,
        autonomy="delegate",
    )
    runtime.spawn(config, lane, "engineer@a1b2c3-0001", {"id": "t1", "title": "x"})
    return seen


@pytest.mark.parametrize("lane", ["eng", "ci", "master", "plan"])
def test_claude_swarm_display_name_is_mentionable(tmp_path, lane):
    seen = _spawn_seen(tmp_path, {lane: {"agent": "claude"}}, lane=lane)
    argv = seen["argv"]
    assert argv[argv.index("--name") + 1] == "engineer-a1b2c3-0001"


def test_claude_resume_uses_a_mentionable_display_name(tmp_path):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    runtime.resume(config, agent, "you were restored")
    argv = seen["runs"][0]
    assert argv[argv.index("--name") + 1] == "engineer-a1b2c3-0001"
    assert seen["env"]["AGENTIHOOKS_AGENT_NAME"] == "engineer@a1b2c3-0001"


@pytest.mark.parametrize("pin", ["claude", "codex"])
@pytest.mark.parametrize("saved_kind", ["launch_assignment", "handoff_envelope", "none"])
def test_a_lane_pin_wins_over_an_opposite_saved_harness(tmp_path, monkeypatch, pin, saved_kind):
    from scripts.swarm import model_pick

    opposite = "codex" if pin == "claude" else "claude"
    saved = {
        "profile": "engineer",
        "harness": opposite,
        "model": "gpt-6.1-sol" if opposite == "codex" else "opus",
        "effort": "high",
        "account": "old-account",
        "model_source": "old-classifier",
    }
    task = {"id": "t1", "title": "Fix routing", "profile": "engineer"}
    if saved_kind == "launch_assignment":
        task[saved_kind] = saved
    elif saved_kind == "handoff_envelope":
        task[saved_kind] = {"launch": saved}
        task["handoff"] = "Original task context"
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    def pick(harness, lane, task, environ, bounds, default_model):
        seen["classifier_harness"] = harness
        return model_pick.ModelPick("", "high", "classifier", 0.9)

    monkeypatch.setattr(model_pick, "pick", pick)
    runtime = HerdrRuntime(
        home=tmp_path,
        run=run,
        choose=lambda requested, environ: (requested or opposite, "requested" if requested else "priority"),
    )
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"eng": {"agent": pin, "effort": "auto"}},
        autonomy="delegate",
    )
    placed = runtime.spawn(config, "eng", "engineer@a1b2c3-0001", task)
    argv = seen["argv"]
    assert argv[argv.index("--agent") + 1] == pin
    assert placed.harness == pin
    assert seen["classifier_harness"] == pin
    assert placed.model_source == "classifier"
    assert "--route" not in argv


@pytest.mark.parametrize(("lane", "label"), [("eng", "lane harness"), ("master", "master affinity")])
def test_a_codex_lane_pin_refuses_a_claude_only_profile(tmp_path, monkeypatch, lane, label):
    from scripts.swarm.runtime import plugins
    from scripts.swarm.tick import SpawnError

    monkeypatch.setattr(plugins, "claude_only", lambda profile: True)
    with pytest.raises(SpawnError) as error:
        _spawn_seen(tmp_path, {lane: {"agent": "codex", "profile": "engineer"}}, lane=lane)
    assert str(error.value) == f"{label} codex cannot mount the claude only profile engineer"
    assert error.value.status == "unsupported"


def _passed(argv):
    return argv[argv.index("--") + 1 :] if "--" in argv else []


def test_spawn_passes_a_codex_lane_agent_model_and_effort_to_init_agent(tmp_path):
    seen = _spawn_seen(tmp_path, {"eng": {"agent": "codex", "model": "gpt-6.1-sol", "effort": "medium"}})
    assert seen["requested"] == "codex"
    assert seen["argv"][seen["argv"].index("--agent") + 1] == "codex"
    assert _passed(seen["argv"]) == ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="medium"']


def test_spawn_passes_a_claude_lane_model_and_effort_to_init_agent(tmp_path):
    seen = _spawn_seen(tmp_path, {"eng": {"agent": "claude", "model": "sonnet", "effort": "medium"}})
    assert seen["requested"] == "claude"
    assert _passed(seen["argv"]) == ["--model", "sonnet", "--effort", "medium"]


def test_a_claude_planner_starts_in_plan_mode(tmp_path):
    passed = _passed(_spawn_seen(tmp_path, {"plan": {"agent": "claude"}}, lane="plan")["argv"])
    assert passed[passed.index("--permission-mode") + 1] == "plan"


@pytest.mark.parametrize(("lane", "agent"), [("eng", "claude"), ("ci", "claude"), ("plan", "codex")])
def test_only_a_claude_planner_starts_in_plan_mode(tmp_path, lane, agent):
    assert "--permission-mode" not in _passed(_spawn_seen(tmp_path, {lane: {"agent": agent}}, lane=lane)["argv"])


def test_a_codex_planner_starts_with_a_read_only_repo_and_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import daemon

    monkeypatch.setenv("HOME", "/h")
    monkeypatch.setenv("LEDGER_DIR", "/l")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("WORKTREE_ROOT", raising=False)
    monkeypatch.setattr(daemon, "local_checkout", lambda repo: "/hive/dev/repo")
    monkeypatch.setattr(tempfile, "tempdir", "/t")
    passed = _passed(_spawn_seen(tmp_path, {"plan": {"agent": "codex"}}, lane="plan")["argv"])
    assert passed[-4:] == [
        "-c",
        'permissions.planner={extends=":read-only", network={enabled=true}, '
        'filesystem={"/l"="write", "/h/.agentihooks/swarm"="write", "/h/scratchpad"="write", '
        f'"{tmp_path}/state/ledger-exports"="write", "{tmp_path}/state/inbox-outbox"="write", '
        '"/hive/dev/repo/.git"="write", "/h/dev/worktrees"="write", '
        '"/t"="write"}}',
        "-c",
        'default_permissions="planner"',
    ]


def _grants(ledger: str, home: str, exports: str) -> str:
    return (
        'permissions.planner={extends=":read-only", network={enabled=true}, '
        f'filesystem={{"{ledger}"="write", "{home}/.agentihooks/swarm"="write", "{home}/scratchpad"="write", '
        f'"{exports}"="write", "{Path(exports).parent}/inbox-outbox"="write", "/repo/.git"="write", '
        f'"{home}/dev/worktrees"="write", "/t"="write"}}}}'
    )


@pytest.mark.parametrize(
    ("environ", "ledger", "home"),
    [
        ({"HOME": "/x"}, "/x/development-ledger", "/x"),
        ({"HOME": "/x", "LEDGER_DIR": "~/led"}, "/h/led", "/x"),
        ({}, "/p/development-ledger", "/p"),
        ({"HOME": ""}, "/p/development-ledger", "/p"),
    ],
)
def test_a_codex_planner_writes_its_ledger_home_and_scratchpad(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], ledger: str, home: str
) -> None:
    monkeypatch.setenv("HOME", "/h")
    monkeypatch.setattr(Path, "home", lambda: Path("/p"))
    monkeypatch.setattr(tempfile, "tempdir", "/t")
    assert codex_plan_mode(environ, "/repo") == [
        "-c",
        _grants(ledger, home, "/p/.agentihooks/ledger-exports"),
        "-c",
        'default_permissions="planner"',
    ]


def test_a_codex_planner_quotes_each_granted_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: Path("/p"))
    monkeypatch.setattr(tempfile, "tempdir", "/t")
    assert codex_plan_mode({"HOME": '/q"x'}, "/repo")[1] == _grants(
        r"/q\"x/development-ledger", r"/q\"x", "/p/.agentihooks/ledger-exports"
    )


@pytest.mark.parametrize(("lane", "agent"), [("eng", "codex"), ("ci", "codex"), ("plan", "claude")])
def test_only_a_codex_planner_starts_read_only(tmp_path, lane, agent):
    passed = _passed(_spawn_seen(tmp_path, {lane: {"agent": agent}}, lane=lane)["argv"])
    assert 'default_permissions="planner"' not in passed
    assert not any(arg.startswith("permissions.planner=") for arg in passed)


def test_an_auto_lane_falls_back_to_the_automatic_choice(tmp_path):
    seen = _spawn_seen(tmp_path, {"eng": {"agent": "auto", "model": "auto", "effort": "auto"}})
    assert seen["requested"] == "" and _passed(seen["argv"]) == ["--model", "opus", "--effort", "medium"]


def test_a_lane_without_an_entry_falls_back_to_the_automatic_choice(tmp_path):
    seen = _spawn_seen(tmp_path, {"eng": {"agent": "codex"}}, lane="ci")
    assert seen["requested"] == "" and _passed(seen["argv"]) == ["--model", "opus", "--effort", "medium"]


def test_a_lane_model_goes_to_the_automatically_chosen_agent(tmp_path):
    seen = _spawn_seen(tmp_path, {"eng": {"agent": "auto", "model": "sonnet", "effort": "auto"}})
    assert seen["requested"] == "" and _passed(seen["argv"]) == ["--model", "sonnet", "--effort", "high"]


def test_the_lane_role_replaces_the_default_role_in_the_prompt(tmp_path):
    _spawn_seen(tmp_path, {"eng": {"role": "a reviewer who only reads"}})
    text = (tmp_path / "sw" / "prompts" / "engineer@a1b2c3-0001.md").read_text()
    assert text.startswith("You are engineer@a1b2c3-0001, a reviewer who only reads in swarm sw,")


@pytest.mark.parametrize(
    ("reason", "choice"),
    [("priority", "other"), ("rotation", "rotation"), ("fallthrough: claude is at its session cap", "overflow")],
)
def test_a_spawn_carries_the_router_choice_kind(tmp_path, reason, choice):
    def run(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("codex", reason))
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"eng": {"agent": "auto"}},
        autonomy="delegate",
    )
    placed = runtime.spawn(config, "eng", "engineer@a1b2c3-0001", {"id": "t1", "title": "x"})
    assert placed.choice == choice


def test_a_claude_only_profile_asks_the_plain_choice_for_claude_with_the_environment(tmp_path, monkeypatch):
    from scripts.profiles import plugins

    monkeypatch.setattr(plugins, "claude_only", lambda name: name == "frontend")
    monkeypatch.setenv("AGENTIHOOKS_PROBE", "1")
    seen = {}

    def choose(requested, environ):
        seen.update(requested=requested, probe=environ.get("AGENTIHOOKS_PROBE"))
        return requested, "requested"

    def run(argv, **kwargs):
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=choose)
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"eng": {"agent": "auto"}},
        autonomy="delegate",
    )
    runtime.spawn(config, "eng", "engineer@a1b2c3-0001", {"id": "t1", "title": "x", "profile": "frontend"})
    assert seen == {"requested": "claude", "probe": "1"}


def _listed(pane_id, session):
    return {"name": pane_id, "pane_id": pane_id, "agent": "claude", "agent_status": "working", "agent_session": session}


def test_conversations_maps_each_pane_herdr_lists_to_its_conversation_id(tmp_path):
    seen = []
    agents = [
        _listed("w1:p1", {"agent": "claude", "kind": "id", "source": "herdr:claude", "value": "5c90d80c"}),
        _listed("w1:p2", {"agent": "codex", "kind": "id", "source": "herdr:codex", "value": "019a-codex"}),
        _listed("w1:p3", {"agent": "claude", "kind": "path", "value": "/some/transcript.jsonl"}),
        _listed("w1:p4", {"agent": "claude", "kind": "id", "value": ""}),
        _listed("w1:p5", None),
        {"pane_id": "w1:p6", "agent": "claude"},
    ]
    runtime = HerdrRuntime(home=tmp_path, herdr=lambda args: seen.append(args) or {"agents": agents})
    assert runtime.conversations() == {
        "w1:p1": "5c90d80c",
        "w1:p2": "019a-codex",
        "w1:p3": "",
        "w1:p4": "",
        "w1:p5": "",
        "w1:p6": "",
    }
    assert seen == [["agent", "list"]]


def test_conversations_is_none_when_herdr_cannot_answer(tmp_path):
    def down(args):
        raise RuntimeError("herdr: no server")

    assert HerdrRuntime(home=tmp_path, herdr=down).conversations() is None


def _session(session_id, name):
    from scripts.terminate_agent import Session

    return Session(session_id, "claude", name, None, "", "alive")


def test_a_pane_herdr_gives_no_id_takes_its_named_sessions_main_id(tmp_path, monkeypatch):
    import scripts.terminate_agent

    main = "891dd446-d34e-4a9b-a14f-6868322802a4"
    monkeypatch.setattr(
        scripts.terminate_agent,
        "sessions",
        lambda: [
            _session("ac713ad0096d0dc4b", "master@a1b2c3-0002"),
            _session(main, "master@a1b2c3-0002"),
            _session("0b9b1c64-4c55-4d8d-9a43-0f3f0c1e2a11", ""),
            _session("af0e1c2d-1111-4222-8333-444455556666", "engineer@a1b2c3-0001"),
        ],
    )
    agents = [
        {"name": "master-a1b2c3-0002", "pane_id": "w1:m1", "agent_session": None},
        {
            "name": "engineer-a1b2c3-0001",
            "pane_id": "w1:p1",
            "agent_session": {"kind": "id", "value": "5c90d80c"},
        },
        {"name": "engineer-a1b2c3-0009", "pane_id": "w1:p2", "agent_session": None},
    ]
    runtime = HerdrRuntime(home=tmp_path, herdr=lambda args: {"agents": agents})
    assert runtime.conversations() == {"w1:m1": main, "w1:p1": "5c90d80c", "w1:p2": ""}


def _resuming(tmp_path, reported, harness="claude"):
    from scripts.swarm.store import AgentRecord

    seen = {"runs": [], "herdr": []}

    def run(argv, **kwargs):
        seen["runs"].append(argv)
        seen.setdefault("env", kwargs.get("env"))
        out = "status=started\nroute_status=routed\npane_id=w2:p9\naccount=a1\nmodel=opus\neffort=high\n"
        return SimpleNamespace(returncode=0, stdout=validated(argv, out), stderr="")

    def herdr(args):
        seen["herdr"].append(args)
        return {"agents": [_listed("w2:p9", {"kind": "id", "value": reported})]}

    runtime = HerdrRuntime(home=tmp_path, run=run, herdr=herdr, choose=lambda *_: ("claude", "open"))
    runtime.sleep = lambda seconds: None
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="delegate",
    )
    agent = AgentRecord(
        "engineer@a1b2c3-0001",
        "eng",
        "t1",
        harness=harness,
        account="a1",
        model="opus",
        effort="high",
        profile="engineer",
        conversation_id="c0ffee",
    )
    return runtime, config, agent, seen


@pytest.mark.codex_rollouts
def test_a_codex_resume_without_its_saved_rollout_fails_before_any_launch(tmp_path):
    from scripts.swarm.tick import SpawnError

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness="codex")
    with pytest.raises(SpawnError, match="no saved rollout for conversation c0ffee") as error:
        runtime.resume(config, agent, "you were restored")
    assert error.value.status == "unsupported"
    assert seen["runs"] == []


@pytest.mark.codex_rollouts
def test_a_codex_resume_finds_its_rollout_in_an_earlier_rendered_home(tmp_path):
    from scripts.profiles import homes, render

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness="codex")
    earlier = render.rendered_root() / homes.HOMES / "engineer" / "9e1049fb7b28-old" / "codex" / "sessions" / "2026"
    earlier.mkdir(parents=True)
    (earlier / "rollout-2026-10-18T16-13-16-c0ffee.jsonl").write_text("{}\n")
    placed = runtime.resume(config, agent, "you were restored")
    assert placed.conversation_id == "c0ffee"
    assert "--resume" in seen["runs"][0]


def test_resume_relaunches_the_same_harness_name_task_and_account_into_its_conversation(tmp_path):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness="codex")
    placed = runtime.resume(config, agent, "you were restored")
    argv = seen["runs"][0]
    assert argv[argv.index("--name") + 1] == "engineer@a1b2c3-0001"
    assert argv[argv.index("--agent") + 1] == "codex"
    assert argv[argv.index("--resume") + 1] == "c0ffee"
    assert argv[argv.index("--dir") + 1] == str(tmp_path)
    assert argv[argv.index("--workspace") + 1] == f"{tmp_path.name.replace('_', '-')}-a1b2c3"
    assert _passed(argv)[:2] == ["--route", "a1"] and "-m" in _passed(argv)
    assert Path(argv[argv.index("--prompt-file") + 1]).read_text() == "you were restored"
    assert (seen["env"]["AGENTIHOOKS_SWARM_LANE"], seen["env"]["AGENTIHOOKS_SWARM_TASK"]) == ("eng", "t1")
    assert (placed.pane_id, placed.harness, placed.account) == ("w2:p9", "codex", "a1")


@pytest.mark.parametrize(("recorded", "profile"), [("frontend", "frontend"), ("engineer", "engineer")])
def test_resume_relaunches_on_the_profile_the_agent_was_spawned_with(tmp_path, recorded, profile):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    runtime.resume(config, replace(agent, profile=recorded), "you were restored")
    argv = seen["runs"][0]
    assert argv[argv.index("--profile") + 1] == profile


def test_a_proof_swarm_agent_launches_into_the_space_named_by_its_slug(tmp_path):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness="codex")
    config.slug, config.scratch = "proof-a1b2c3-dn1-1", False
    runtime.resume(config, agent, "you were restored")
    argv = seen["runs"][0]
    assert argv[argv.index("--workspace") + 1] == "proof-a1b2c3-dn1-1"


def test_resume_without_an_account_lets_the_router_pick_one(tmp_path):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    runtime.resume(config, replace(agent, account=""), "you were restored")
    assert "--route" not in _passed(seen["runs"][0])


SHELL = {"name": "bash", "argv": ["bash"]}
CLAUDE = {"name": "claude", "argv": ["claude", "--resume", "c0ffee"]}


def _restored_pane(runtime, session, processes, fails=False):
    from scripts.herdr_host import HerdrError

    listed = runtime.herdr
    asked = []

    def herdr(args):
        if args[0] == "pane":
            asked.append(args)
            if fails:
                raise HerdrError("herdr pane get: no such pane")
            if args[1] == "get":
                return {"pane": {"pane_id": args[2], "agent_session": session}}
            return {"process_info": {"foreground_processes": processes}}
        return listed(args)

    runtime.herdr = herdr
    return asked


@pytest.mark.feature("swarm-reopens-in-restored-pane")
def test_resume_reopens_the_agent_in_the_pane_herdr_restored_for_it(tmp_path):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    asked = _restored_pane(runtime, {"kind": "id", "value": "c0ffee"}, [SHELL])
    placed = runtime.resume(config, replace(agent, pane_id="w2:p9"), "you were restored")
    argv = seen["runs"][0]
    assert argv[argv.index("--pane") + 1] == "w2:p9"
    assert argv.index("--pane") < argv.index("--")
    assert asked == [["pane", "get", "w2:p9"], ["pane", "process-info", "--pane", "w2:p9"]]
    assert placed.pane_id == "w2:p9"


@pytest.mark.feature("swarm-reopens-in-restored-pane")
@pytest.mark.parametrize(
    ("session", "processes", "fails"),
    [
        ({"kind": "id", "value": "someone-else"}, [SHELL], False),
        ({"kind": "id", "value": "c0ffee"}, [CLAUDE], False),
        ({"kind": "id", "value": "c0ffee"}, [SHELL, CLAUDE], False),
        ({"kind": "id", "value": "c0ffee"}, [], False),
        (None, [SHELL], False),
        ({"kind": "id", "value": "c0ffee"}, [SHELL], True),
    ],
)
def test_resume_opens_a_new_pane_unless_its_own_waits_as_a_bare_shell(tmp_path, session, processes, fails):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    _restored_pane(runtime, session, processes, fails)
    runtime.resume(config, replace(agent, pane_id="w2:p9"), "you were restored")
    assert "--pane" not in seen["runs"][0]


@pytest.mark.feature("swarm-reopens-in-restored-pane")
def test_an_agent_without_a_recorded_pane_never_asks_herdr_about_one(tmp_path):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    asked = _restored_pane(runtime, {"kind": "id", "value": "c0ffee"}, [SHELL])
    runtime.resume(config, agent, "you were restored")
    assert asked == [] and "--pane" not in seen["runs"][0]


@pytest.mark.feature("swarm-reopens-in-restored-pane")
def test_an_agent_without_a_conversation_never_takes_a_pane_without_one(tmp_path):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "")
    asked = _restored_pane(runtime, None, [SHELL])
    runtime.resume(config, replace(agent, pane_id="w2:p9", conversation_id=""), "you were restored")
    assert asked == [] and "--pane" not in seen["runs"][0]


def test_a_resume_herdr_never_shows_in_its_conversation_is_closed_and_fails(tmp_path, scratch):
    from scripts.swarm.tick import SpawnError

    homes = scratch("t1")
    runtime, config, agent, seen = _resuming(tmp_path, "someone-else")
    ended = []
    runtime.end = lambda name, pid, homes, start=0: ended.append((name, pid, homes)) or Outcome()
    with pytest.raises(SpawnError, match="conversation c0ffee") as error:
        runtime.resume(config, agent, "you were restored")
    assert error.value.status == "ambiguous"
    assert ended == [("engineer@a1b2c3-0001", 123, homes)]
    assert not any("terminate-agent" in argv for argv in seen["runs"])
    assert ["pane", "close", "w2:p9"] in seen["herdr"]


def test_a_resume_whose_launch_fails_terminates_that_agent(tmp_path):
    from scripts.swarm.tick import SpawnError

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    launched = runtime.run
    refused = "agentihooks init-agent: the harness did not report its route within 90s"

    def failing(argv, **kwargs):
        if "init-agent" in argv:
            seen["runs"].append(argv)
            return SimpleNamespace(returncode=3, stdout="", stderr=refused + "\n")
        return launched(argv, **kwargs)

    runtime.run = failing
    with pytest.raises(SpawnError) as error:
        runtime.resume(config, agent, "you were restored")
    assert str(error.value) == refused
    assert [argv[1:] for argv in seen["runs"] if "terminate-agent" in argv] == [
        ["terminate-agent", "engineer@a1b2c3-0001", "--force-shared"]
    ]


def test_a_codex_launch_must_start_its_harness_inside_the_start_timeout(tmp_path):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness="codex")
    runtime.resume(config, agent, "you were restored")
    argv = seen["runs"][0]
    assert (argv[argv.index("--start-timeout") + 1], argv[argv.index("--route-timeout") + 1]) == ("30", "30")


@pytest.mark.parametrize(
    "lane,harness,launch,source",
    [
        ("master", "claude", ["--model", "sonnet", "--effort", "xhigh"], "frontier"),
        ("master", "codex", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="xhigh"'], "frontier"),
        ("eng", "claude", ["--model", "opus", "--effort", "medium"], "lane-default"),
        ("eng", "codex", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="medium"'], "lane-default"),
    ],
)
def test_resume_uses_defaults_when_no_resolved_model_was_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str, harness: str, launch: list[str], source: str
) -> None:
    from dataclasses import replace

    for key in ("CLAUDE_MODEL", "CLAUDE_EFFORT", "CODEX_MODEL", "CODEX_EFFORT"):
        monkeypatch.delenv(f"AGENTIHOOKS_{key}", raising=False)
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness=harness)
    config.lanes = {"master": {"model": "sonnet", "effort": "low"}}
    placed = runtime.resume(config, replace(agent, lane=lane, model="", effort=""), "you were restored")
    passed = _passed(seen["runs"][0])
    route = "claude-ai" if (lane, harness) == ("master", "claude") else "a1"
    assert (passed[:2], passed[-len(launch) :]) == (["--route", route], launch)
    assert placed.model_source == source


def test_resume_relaunches_on_the_model_and_effort_its_lane_names(tmp_path):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    config.lanes = {"eng": {"model": "fable", "effort": "medium"}}
    runtime.resume(config, replace(agent, model="", effort=""), "you were restored")
    assert _passed(seen["runs"][0]) == ["--route", "a1", "--model", "fable", "--effort", "medium"]


def test_resume_preserves_the_recorded_resolved_model_and_effort(tmp_path):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    config.lanes = {"eng": {"model": "opus", "effort": "high"}}
    runtime.resume(config, replace(agent, model="sonnet", effort="medium"), "continue")
    assert _passed(seen["runs"][0]) == ["--route", "a1", "--model", "sonnet", "--effort", "medium"]


@pytest.mark.feature("launch-model-suits-harness")
@pytest.mark.parametrize(
    ("harness", "pinned", "launch"),
    [
        ("codex", "opus", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="medium"']),
        ("claude", "gpt-6.1-sol", ["--model", "opus", "--effort", "medium"]),
    ],
)
def test_a_resume_with_no_recorded_model_never_takes_the_other_harness_pinned_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, pinned: str, launch: list[str]
) -> None:
    from dataclasses import replace

    for key in ("CLAUDE_MODEL", "CLAUDE_EFFORT", "CODEX_MODEL", "CODEX_EFFORT"):
        monkeypatch.delenv(f"AGENTIHOOKS_{key}", raising=False)
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness=harness)
    config.lanes = {"eng": {"model": pinned, "effort": "medium"}}
    runtime.resume(config, replace(agent, model="", effort=""), "you were restored")
    assert _passed(seen["runs"][0]) == ["--route", "a1", *launch]


@pytest.mark.feature("launch-model-suits-harness")
@pytest.mark.parametrize(
    ("harness", "recorded", "launch"),
    [
        ("codex", "opus", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="high"']),
        ("claude", "gpt-6.1-sol", ["--model", "opus", "--effort", "high"]),
    ],
)
def test_a_resume_never_relaunches_a_recorded_model_of_the_other_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, recorded: str, launch: list[str]
) -> None:
    from dataclasses import replace

    for key in ("CLAUDE_MODEL", "CLAUDE_EFFORT", "CODEX_MODEL", "CODEX_EFFORT"):
        monkeypatch.delenv(f"AGENTIHOOKS_{key}", raising=False)
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness=harness)
    runtime.resume(config, replace(agent, model=recorded), "you were restored")
    assert _passed(seen["runs"][0]) == ["--route", "a1", *launch]


@pytest.mark.feature("launch-model-suits-harness")
@pytest.mark.parametrize(
    ("harness", "pinned", "launch"),
    [
        ("codex", "opus", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="medium"']),
        ("claude", "gpt-6.1-sol", ["--model", "opus", "--effort", "medium"]),
    ],
)
def test_a_lane_outside_eng_and_ci_never_launches_the_other_harness_pinned_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, pinned: str, launch: list[str]
) -> None:
    task = {"id": "t1", "title": "Slice the phase", "difficulty": "S", "rank": "normal"}
    lanes = {"plan": {"model": pinned, "effort": "medium"}}
    assert _launched(tmp_path, monkeypatch, "plan", task, lanes=lanes, harness=harness) == launch


@pytest.mark.feature("launch-model-suits-harness")
def test_a_claude_first_life_on_a_codex_pinned_engineer_lane_launches_the_claude_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = {"id": "t1", "title": "Fix typo", "difficulty": "S", "rank": "normal"}
    lanes = {"eng": {"model": "gpt-6.1-sol", "effort": "medium"}}
    launched = _launched(tmp_path, monkeypatch, "eng", task, lanes=lanes, harness="claude")
    assert launched == ["--model", "opus", "--effort", "medium"]


@pytest.mark.feature("launch-model-suits-harness")
@pytest.mark.parametrize(
    ("harness", "saved_model", "launch"),
    [
        ("codex", "opus", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="medium"']),
        ("claude", "gpt-6.1-sol", ["--model", "opus", "--effort", "medium"]),
        ("claude", "sonnet", ["--model", "sonnet", "--effort", "medium"]),
    ],
)
def test_a_successor_never_launches_a_saved_model_of_the_other_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, saved_model: str, launch: list[str]
) -> None:
    from scripts.swarm.templates import DEFAULT_PROFILES

    saved = {"profile": DEFAULT_PROFILES["eng"], "harness": harness, "model": saved_model, "effort": "medium"}
    task = {"id": "t1", "title": "Fix typo", "handoff_envelope": {"launch": saved}}
    assert _launched(tmp_path, monkeypatch, "eng", task, harness=harness) == launch


def _past_the_login(passed: list[str], title: str) -> list[str]:
    login = ["--route", "claude-ai", "--remote-control", title, "--remote-control-session-name-prefix"]
    assert passed[: len(login)] == login
    return passed[len(login) + 1 :]


def _launched(tmp_path, monkeypatch, lane, task, lanes=None, harness="claude", env=None):
    for key in ("MODEL", "EFFORT"):
        for agent in ("CLAUDE", "CODEX"):
            monkeypatch.delenv(f"AGENTIHOOKS_{agent}_{key}", raising=False)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    task = {**task, **({"seat": task.get("seat", "master-2@sw")} if lane == "master" else {})}
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: (harness, "open"))
    auto = {"agent": "auto", "model": "auto", "effort": "auto"}
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes=lanes if lanes is not None else {name: auto for name in ("eng", "ci", "plan", "master")},
        autonomy="delegate",
    )
    if task.get("handoff") and not task.get("handoff_envelope"):
        from scripts.swarm.templates import DEFAULT_PROFILES

        task = {
            **task,
            "handoff_envelope": {
                "launch": {
                    "profile": DEFAULT_PROFILES[lane],
                    "harness": harness,
                    "model": "opus" if harness == "claude" else "gpt-6.1-sol",
                    "effort": "high",
                }
            },
        }
    runtime.spawn(config, lane, "agent@a1b2c3-0001", task)
    passed = _passed(seen["argv"])
    if task.get("seat", "").startswith("master-") and harness == "claude":
        number = task["seat"].removeprefix("master-").partition("@")[0]
        passed = _past_the_login(passed, f"master {number} · sw")
    if passed[-2:] == PLAN_MODE:
        return passed[:-2]
    if passed[-2:] == ["-c", 'default_permissions="planner"'] and passed[-3].startswith("permissions.planner="):
        return passed[:-4]
    return passed


def test_spawn_records_launch_preparation_and_waited_subprocess_cost(tmp_path, monkeypatch, capsys):
    import json

    from scripts.swarm import timing

    with timing.tick("sw"):
        _launched(tmp_path, monkeypatch, "eng", {"id": "t1", "title": "x"})
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines() if '"swarm_tick_step"' in line]
    finished = {row["step"] for row in rows if row["phase"] == "finished"}
    assert {
        "scripts.swarm.profile_choice.choose",
        "scripts.swarm.prompt.build",
        "scripts.swarm.priming_trace.write",
        "scripts.swarm.model_pick.pick",
        "scripts.swarm.runtime.HerdrRuntime._launch",
    } <= finished
    assert all(row["slug"] == "sw" for row in rows)
    assert all(row["outcome"] == "success" for row in rows if row["phase"] == "finished")


def test_spawn_preserves_profile_and_prompt_boundary_arguments(tmp_path, monkeypatch):
    from scripts.swarm import profile_choice, prompt

    observed = []

    def choose(config, lane, task, environ, hosted):
        assert config.slug == "sw"
        assert lane == "eng"
        assert getattr(config, "overlays", {}) == {}
        assert hosted == ()
        assert task == {"id": "t1", "title": "x"}
        observed.append("profile")
        return profile_choice.ProfileDecision("engineer", "task", "engineering work")

    def build(slug, repo, lane, name, task, *, role, autonomy):
        assert slug == "sw"
        assert repo == str(tmp_path)
        assert lane == "eng"
        assert name == "agent@a1b2c3-0001"
        assert task == {"id": "t1", "title": "x", "harness": "claude"}
        assert role == ""
        assert autonomy == "delegate"
        observed.append("prompt")
        return "fixture prompt"

    monkeypatch.setattr(profile_choice, "choose", choose)
    monkeypatch.setattr(prompt, "build", build)
    _launched(tmp_path, monkeypatch, "eng", {"id": "t1", "title": "x"})
    assert observed == ["profile", "prompt"]


def test_spawn_passes_the_pinned_claim_to_the_shared_launcher(tmp_path):
    import json

    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "open"))
    config = SimpleNamespace(
        slug="swarm-buildout", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate"
    )
    fence = {"key": "claim-a", "revision": 7}
    runtime.spawn(config, "eng", "swarm-buildout-eng-4", {"id": "t4", "title": "x", "claim_fence": fence})
    args = seen["argv"]
    assert json.loads(args[args.index("--claim-fence") + 1]) == fence


@pytest.mark.parametrize(
    ("task", "flag"),
    [({"launch_until_ms": 1793300000000}, ["1793300000000"]), ({"launch_until_ms": 0}, ["0"]), ({}, [])],
)
def test_spawn_passes_the_order_launch_end_to_the_shared_launcher(tmp_path, task, flag):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "open"))
    config = SimpleNamespace(
        slug="swarm-buildout", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate"
    )
    runtime.spawn(config, "eng", "swarm-buildout-eng-4", {"id": "t4", "title": "x", **task})
    args = seen["argv"]
    assert (args[args.index("--launch-until") + 1 :][:1] if "--launch-until" in args else []) == flag


SEAT_TASKS = {
    "eng": {"id": "t1", "title": "x"},
    "ci": {"id": "t1", "title": "x"},
    "plan": {"id": "t1", "title": "x"},
    "master": {"id": "master", "peer": ""},
}


@pytest.mark.parametrize("lane", sorted(SEAT_TASKS))
@pytest.mark.parametrize("handoff", [None, "# Handoff\n<!-- handoff complete -->"])
def test_every_seat_launch_carries_its_claude_model_and_lane_effort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str, handoff: str | None
) -> None:
    from scripts.swarm.templates import DEFAULT_PROFILES

    transfer = (
        {
            "handoff": handoff,
            "handoff_envelope": {
                "launch": {
                    "profile": DEFAULT_PROFILES[lane],
                    "harness": "claude",
                    "model": "opus",
                    "effort": "high",
                }
            },
        }
        if handoff
        else {}
    )
    task = {**SEAT_TASKS[lane], **transfer}
    effort = "high" if lane == "master" or handoff else "medium"
    model = "fable" if lane == "master" else "opus"
    assert _launched(tmp_path, monkeypatch, lane, task) == ["--model", model, "--effort", effort]


@pytest.mark.parametrize("lane", ["master", "plan"])
def test_master_and_plan_seats_never_take_the_task_classifier_pick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    from scripts.swarm import model_pick

    monkeypatch.setattr(model_pick, "pick", lambda *a, **kw: pytest.fail(f"{lane} seat consulted the classifier"))
    task = {**SEAT_TASKS[lane], "handoff": "# Handoff\n<!-- handoff complete -->"}
    model = "fable" if lane == "master" else "opus"
    assert _launched(tmp_path, monkeypatch, lane, task) == ["--model", model, "--effort", "high"]


@pytest.mark.parametrize("handoff", [None, "# Handoff\n<!-- handoff complete -->"])
@pytest.mark.parametrize(
    "harness,launch",
    [
        ("claude", ["--model", "sonnet", "--effort", "high"]),
        ("codex", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="high"']),
    ],
)
def test_a_master_launches_on_the_master_model_at_high_effort_whatever_the_lane_effort_or_environment_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, launch: list[str], handoff: str | None
) -> None:
    lanes = {"master": {"agent": harness, "model": "sonnet", "effort": "low"}}
    env = {f"AGENTIHOOKS_{harness.upper()}_MODEL": "haiku", f"AGENTIHOOKS_{harness.upper()}_EFFORT": "low"}
    task = {**SEAT_TASKS["master"], **({"handoff": handoff} if handoff else {})}
    assert _launched(tmp_path, monkeypatch, "master", task, lanes, harness=harness, env=env) == launch


MASTER_RANGES = [
    (("medium", "xhigh"), "high:high"),
    (("low", "medium"), "high:high"),
    (("medium", "max"), "high:high"),
]


@pytest.mark.parametrize("bounds,handed", MASTER_RANGES)
def test_a_non_front_door_master_successor_launches_at_its_high_ceiling_whatever_its_saved_launch_or_the_range_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bounds: tuple[str, str], handed: str
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_CLAUDE_EFFORT", raising=False)
    seen = {}

    def run(argv, **kwargs):
        seen.update(argv=argv, env=kwargs["env"])
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "open"))
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="delegate",
        effort_min=bounds[0],
        effort_max=bounds[1],
    )
    launch = {"profile": "master", "harness": "claude", "model": "opus", "effort": "medium"}
    task = {
        "id": "master",
        "peer": "",
        "seat": "master-2@sw",
        "handoff": "# Handoff",
        "handoff_envelope": {"launch": launch},
    }
    runtime.spawn(config, "master", "master@a1b2c3-0002", task)
    launched = _past_the_login(_passed(seen["argv"]), "master 2 · sw")
    assert launched == ["--model", "fable", "--effort", "high"]
    assert seen["env"]["AGENTIHOOKS_SWARM_EFFORT_RANGE"] == handed


@pytest.mark.parametrize("bounds,handed", MASTER_RANGES)
def test_a_non_front_door_resumed_master_launches_at_its_high_ceiling_whatever_its_previous_agent_or_the_range_names(
    tmp_path: Path, bounds: tuple[str, str], handed: str
) -> None:
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    config.effort_min, config.effort_max = bounds
    master = replace(
        agent,
        name="master@a1b2c3-0001",
        lane="master",
        task="master",
        profile="master",
        seat="master-2@sw",
        effort="medium",
    )
    runtime.resume(config, master, "you were restored")
    launched = _past_the_login(_passed(seen["runs"][0]), "master 2 · sw")
    assert launched == ["--model", "fable", "--effort", "high"]
    assert seen["env"]["AGENTIHOOKS_SWARM_EFFORT_RANGE"] == handed


def _lowest_pick(*args, **kwargs):
    from hooks.classifier import Answer, DecisionResult

    return DecisionResult({"option": Answer("choice", choice="lower", confidence=0.95)}, "luna")


@pytest.mark.parametrize("lane,effort", [("eng", "medium"), ("ci", "medium"), ("plan", "medium"), ("master", "high")])
@pytest.mark.parametrize("harness,model", [("claude", "opus"), ("codex", "gpt-6.1-sol")])
def test_a_live_classifier_never_launches_a_seat_below_the_default_model_and_its_lane_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str, effort: str, harness: str, model: str
) -> None:
    from scripts.init_agent import model_flags
    from scripts.swarm import model_pick

    monkeypatch.setattr(model_pick, "decide", _lowest_pick)
    launched = _launched(tmp_path, monkeypatch, lane, SEAT_TASKS[lane], harness=harness)
    seat_model = "fable" if (lane, harness) == ("master", "claude") else model
    assert launched == model_flags(harness, seat_model, effort)


def test_a_swarm_config_model_launches_as_named_with_the_classifier_live(tmp_path, monkeypatch):
    from scripts.swarm import model_pick

    monkeypatch.setattr(model_pick, "decide", _lowest_pick)
    lanes = {"eng": {"agent": "claude", "model": "sonnet", "effort": "auto"}}
    assert _launched(tmp_path, monkeypatch, "eng", SEAT_TASKS["eng"], lanes) == [
        "--model",
        "sonnet",
        "--effort",
        "high",
    ]


@pytest.mark.parametrize("harness,model", [("claude", "sonnet"), ("codex", "gpt-6-sol")])
@pytest.mark.parametrize("lane", ["eng", "ci", "plan", "master"])
def test_configured_models_reach_each_launch_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, model: str, lane: str
) -> None:
    for agent in ("CLAUDE", "CODEX"):
        for field in ("MODEL", "EFFORT"):
            monkeypatch.delenv(f"AGENTIHOOKS_{agent}_{field}", raising=False)
    lanes = {lane: {"agent": harness, "model": "auto", "effort": "auto"}}
    config = SwarmConfig(
        "sw",
        str(tmp_path),
        2,
        1,
        code="a1b2c3",
        lanes=lanes,
        claude_model="sonnet",
        codex_model="gpt-6-sol",
    )
    passed = _passed(_spawn_seen(tmp_path, lanes, lane, config)["argv"])
    model_flag = "-m" if harness == "codex" else "--model"
    assert passed[passed.index(model_flag) + 1] == ("fable" if (lane, harness) == ("master", "claude") else model)
    effort = "xhigh" if lane == "master" else "high" if harness == "claude" and lane in ("eng", "ci") else "medium"
    if harness == "codex":
        assert f'model_reasoning_effort="{effort}"' in passed
    else:
        assert passed[passed.index("--effort") + 1] == effort


def test_the_classifier_receives_the_launch_environment(tmp_path, monkeypatch):
    from scripts.swarm import model_pick

    original = model_pick.pick
    monkeypatch.setenv("MODEL_CONTEXT_PROOF", "present")

    def pick(harness, lane, task, environ, bounds, default_model):
        context_present = bool(environ) and environ.get("MODEL_CONTEXT_PROOF") == "present"
        assert context_present
        return original(harness, lane, task, environ, bounds, default_model)

    monkeypatch.setattr(model_pick, "pick", pick)
    _spawn_seen(tmp_path, {"eng": {"agent": "codex", "model": "auto", "effort": "auto"}})


def test_an_empty_lane_model_uses_the_configured_default(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTIHOOKS_CLAUDE_MODEL", raising=False)
    lanes = {"eng": {"agent": "claude", "effort": "medium"}}
    config = SwarmConfig("sw", str(tmp_path), 2, 1, code="a1b2c3", lanes=lanes, claude_model="sonnet")
    passed = _passed(_spawn_seen(tmp_path, lanes, config=config)["argv"])
    assert passed[passed.index("--model") + 1] == "sonnet"


def test_an_unrecorded_resume_uses_the_configured_model(tmp_path):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    config.claude_model = "sonnet"
    runtime.resume(config, replace(agent, model=""), "resume")
    passed = _passed(seen["runs"][0])
    assert passed[passed.index("--model") + 1] == "sonnet"


@pytest.mark.parametrize("lane", sorted(SEAT_TASKS))
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("launch", ["spawn", "successor", "resume"])
def test_every_swarm_launch_subscribes_the_brain_overlay_its_profile_renders(
    tmp_path, monkeypatch, lane, harness, launch
):
    from scripts import select_profile
    from scripts.swarm import model_pick
    from scripts.swarm.templates import DEFAULT_PROFILES

    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    monkeypatch.setattr(model_pick, "pick", lambda *a, **kw: model_pick.ModelPick("m", "high"))
    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: (harness, "open"))
    runtime._holds = lambda *a: True
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="full",
    )
    if launch == "resume":
        agent = AgentRecord(
            "agent@a1b2c3-0001", lane, "t1", harness=harness, profile=DEFAULT_PROFILES[lane], conversation_id="c0ffee"
        )
        runtime.resume(config, agent, "you were restored")
    else:
        handoff = (
            {
                "handoff": "# Handoff\n<!-- handoff complete -->",
                "handoff_envelope": {
                    "launch": {
                        "profile": DEFAULT_PROFILES[lane],
                        "harness": harness,
                        "model": "opus" if harness == "claude" else "gpt-6.1-sol",
                        "effort": "high",
                    }
                },
            }
            if launch == "successor"
            else {}
        )
        runtime.spawn(config, lane, "agent@a1b2c3-0001", {**SEAT_TASKS[lane], **handoff})
    argv = seen["argv"]
    profile = argv[argv.index("--profile") + 1]
    assert profile == DEFAULT_PROFILES[lane]
    root, brain = tmp_path / profile, tmp_path / "brain"
    root.mkdir()
    brain.mkdir()
    (root / "profile.yml").write_text("allowedOverlays: [brain]\n")
    monkeypatch.setattr(select_profile.profiles, "_chain", lambda name: [(name, root), ("brain", brain)])
    monkeypatch.setattr(select_profile.profiles, "render", lambda *a, **kw: None)
    monkeypatch.setattr(select_profile.profiles, "profile_dir", lambda name, worn=(): tmp_path / "rendered" / name)
    env, _ = select_profile.prepare(profile, argv[argv.index("--agent") + 1], "", "", [], {})
    assert "brain" in env["AGENTIHOOKS_BASE_CHANNELS"].split(",")


@pytest.mark.parametrize(("agent", "named"), [("claude", True), ("codex", False)])
def test_a_claude_spawn_asks_init_agent_for_the_inbox_channel(tmp_path, agent, named):
    argv = _spawn_seen(tmp_path, {"eng": {"agent": agent}})["argv"]
    assert ("--inbox-channel" in argv[: argv.index("--")]) is named


@pytest.mark.parametrize(("harness", "named"), [("claude", True), ("codex", False)])
def test_a_claude_resume_asks_init_agent_for_the_inbox_channel(tmp_path, harness, named):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness=harness)
    runtime.resume(config, agent, "you were restored")
    argv = seen["runs"][0]
    assert ("--inbox-channel" in argv[: argv.index("--")]) is named


def test_has_capacity_asks_the_rotation_with_this_environment(tmp_path):

    from scripts import agent_choice

    seen, reasons = [], iter(["rotation", agent_choice.ALL_FULL])
    runtime = HerdrRuntime(
        home=tmp_path, choose=lambda requested, environ: seen.append((requested, environ)) or ("claude", next(reasons))
    )
    assert runtime.has_capacity(None) is True
    assert runtime.has_capacity(None) is False
    assert seen[0] == ("", dict(os.environ))


def test_quota_capacity_reads_this_environment_and_hands_demand_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    from scripts.swarm import capacity

    seen = {}
    monkeypatch.setattr(
        capacity, "accounts", lambda environ, now, refresh: seen.update(environ=environ, now=now, refresh=refresh) or []
    )
    numeric_inputs = capacity.numeric_inputs
    monkeypatch.setattr(
        capacity,
        "numeric_inputs",
        lambda config, rows, agents, demand, requirements, accounts, warned: (
            seen.update(demand=demand) or numeric_inputs(config, rows, agents, demand, requirements, accounts, warned)
        ),
    )
    runtime = HerdrRuntime(home=tmp_path)
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, scaling="manual")
    runtime.quota_capacity(config, [], 5.0, {"eng": 1})
    assert seen == {"environ": dict(os.environ), "now": 5.0, "refresh": False, "demand": {"eng": 1}}
    runtime.quota_capacity(config, [], 5.0, {"eng": 0})
    assert seen["refresh"] is False
    runtime.quota_capacity(config, [], 5.0, {"eng": 0}, refresh=True)
    assert seen["refresh"] is True


def test_rotation_picks_the_fewest_session_seat_or_asks_choose(tmp_path: Path) -> None:
    from scripts import agent_choice
    from scripts.swarm import capacity

    calls = []
    runtime = HerdrRuntime(
        home=tmp_path, choose=lambda requested, environ: calls.append(requested) or ("codex", "requested")
    )
    assert runtime._rotation("", {}) == ("codex", "requested")
    runtime = HerdrRuntime(
        home=tmp_path,
        choose=runtime.choose,
        accounts=[
            capacity.Account("claude", "a", "OPEN", 2, 90, 90, 6),
            capacity.Account("codex", "cx", "OPEN", 0, 90, 90, 6),
        ],
    )
    assert runtime._rotation("", {}) == ("codex", "rotation")
    assert runtime._rotation("claude", {}) == ("codex", "requested")
    runtime = HerdrRuntime(
        home=tmp_path,
        choose=runtime.choose,
        accounts=[capacity.Account("codex", "cx", "CLOSED", 0, 90, 90, 0)],
    )
    assert runtime._rotation("", {}) == ("codex", agent_choice.ALL_FULL)
    assert calls == ["", "claude"]


def test_a_saved_account_is_kept_while_it_has_a_seat(tmp_path: Path) -> None:
    from scripts.swarm import capacity

    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    saved = {
        "profile": "engineer",
        "harness": "claude",
        "model": "opus",
        "effort": "high",
        "account": "old",
        "model_source": "handoff",
    }
    runtime = HerdrRuntime(
        home=tmp_path,
        run=run,
        choose=lambda requested, environ: (requested or "claude", "requested"),
        accounts=[
            capacity.Account("claude", "fresh", "OPEN", 0, 90, 90, 6),
            capacity.Account("claude", "old", "OPEN", 3, 90, 90, 6),
        ],
    )
    config = SimpleNamespace(
        slug="sw", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate"
    )
    task = {"id": "t1", "title": "x", "profile": "engineer", "launch_assignment": saved}
    runtime.spawn(config, "eng", "engineer@a1b2c3-0001", task)
    argv = seen["argv"]
    assert argv[argv.index("--route") + 1] == "old"


@pytest.mark.parametrize("harness,model", [("claude", "opus"), ("codex", "gpt-6.1-sol")])
@pytest.mark.parametrize("reason,expected", [("quota", "fresh"), ("recycle", "old")])
def test_handoff_account_selection_preserves_run_options(
    tmp_path: Path, harness: str, model: str, reason: str, expected: str
) -> None:
    from scripts.swarm import capacity

    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    saved = {
        "profile": "engineer",
        "harness": harness,
        "model": model,
        "effort": "high",
        "account": "old",
        "overlays": ["brain"],
        "profile_decision": {"bundle_revision": "a" * 40},
    }
    runtime = HerdrRuntime(
        home=tmp_path,
        run=run,
        choose=lambda requested, environ: (requested, "requested"),
        accounts=[
            capacity.Account(harness, "old", "OPEN", 0, 30, 90, 2),
            capacity.Account(harness, "fresh", "OPEN", 1, 90, 90, 6),
        ],
    )
    config = SimpleNamespace(
        slug="sw", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate"
    )
    task = {
        "id": "t1",
        "title": "x",
        "handoff": "saved handoff",
        "handoff_envelope": {"reason": reason, "seat": "eng-2@sw", "launch": saved},
        "launch_assignment": saved,
    }
    placed = runtime.spawn(config, "eng", "engineer@a1b2c3-0001", task)
    argv = seen["argv"]
    assert argv[argv.index("--route") + 1] == expected
    assert argv[argv.index("--profile") + 1] == "engineer"
    assert argv[argv.index("--overlay") + 1] == "brain"
    assert argv[argv.index("--agent") + 1] == harness
    if harness == "claude":
        assert argv[argv.index("--model") + 1] == model
        assert argv[argv.index("--effort") + 1] == "high"
    else:
        assert argv[argv.index("-m") + 1] == model
        assert 'model_reasoning_effort="high"' in argv
    assert placed.overlays == ["brain"]
    assert task["handoff_envelope"]["seat"] == "eng-2@sw"


@pytest.mark.parametrize("harness,model", [("claude", "opus"), ("codex", "gpt-6.1-sol")])
def test_quota_handoff_without_another_account_keeps_the_handoff(tmp_path: Path, harness: str, model: str) -> None:
    from scripts.swarm import capacity
    from scripts.swarm.tick import SpawnError

    saved = {"profile": "engineer", "harness": harness, "model": model, "effort": "high", "account": "old"}
    accounts = [capacity.Account(harness, "old", "OPEN", 0, 5, 90, 2)]
    runtime = HerdrRuntime(
        home=tmp_path,
        run=lambda *args, **kwargs: pytest.fail("must not launch on the depleted account"),
        choose=lambda requested, environ: (requested, "requested"),
        accounts=accounts,
    )
    config = SimpleNamespace(
        slug="sw", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate"
    )
    task = {
        "id": "t1",
        "title": "x",
        "handoff": "saved handoff",
        "handoff_envelope": {"reason": "quota", "seat": "eng-2@sw", "launch": saved},
    }
    with pytest.raises(
        SpawnError, match=f"^no claude or codex account can take the quota handoff from {harness} account old: "
    ) as error:
        runtime.spawn(config, "eng", "engineer@a1b2c3-0001", task)
    assert error.value.status == "unavailable"
    assert task["handoff"] == "saved handoff"
    assert task["handoff_envelope"]["launch"] == saved
    assert accounts[0].sessions == 0
