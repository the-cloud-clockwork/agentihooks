from pathlib import Path
from types import SimpleNamespace

import pytest

from hooks.classifier import Answer, DecisionResult
from scripts import init_agent
from scripts.swarm import cli, effort_range, model_pick
from scripts.swarm.keyspace import ROOT as KEY_ROOT
from scripts.swarm.store import SwarmConfig, SwarmError
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_runtime import _launched, _passed, _resuming

TASK = {"id": "t1", "title": "x"}


from tests.swarm.profile_fixture import validated


def _answer(choice):
    return lambda *a, **kw: DecisionResult({"option": Answer("choice", choice=choice, confidence=0.95)}, "luna")


@pytest.mark.parametrize(
    "harness,choice,launch",
    [
        ("claude", "higher", ["--model", "opus", "--effort", "high"]),
        ("claude", "lower", ["--model", "opus", "--effort", "medium"]),
        ("codex", "higher", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="high"']),
        ("codex", "lower", ["-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="medium"']),
    ],
)
def test_a_classifier_answer_launches_inside_the_default_range(tmp_path, monkeypatch, harness, choice, launch):
    monkeypatch.setattr(model_pick, "decide", _answer(choice))
    task = {**TASK, "difficulty": "L"}
    assert _launched(tmp_path, monkeypatch, "eng", task, harness=harness) == launch


def test_a_range_narrowed_to_high_clamps_an_xhigh_pick_to_its_edge(tmp_path, monkeypatch):
    monkeypatch.setattr(model_pick, "decide", _answer("higher"))
    monkeypatch.setattr(effort_range, "DEFAULT", ("medium", "high"))
    task = {**TASK, "difficulty": "L"}
    assert _launched(tmp_path, monkeypatch, "eng", task) == ["--model", "opus", "--effort", "high"]


@pytest.mark.parametrize("lane,edge", [("eng", "high"), ("ci", "high"), ("plan", "high"), ("master", "xhigh")])
def test_a_lane_or_environment_effort_outside_the_range_launches_at_its_edge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str, edge: str
) -> None:
    lanes = {lane: {"agent": "claude", "model": "auto", "effort": "max"}}
    task = {"id": "master", "peer": "", "seat": "master@sw"} if lane == "master" else TASK
    launch_env = {"AGENTIHOOKS_CLAUDE_EFFORT": "max"}
    assert _launched(tmp_path, monkeypatch, lane, task, lanes, env=launch_env)[-2:] == [
        "--effort",
        edge,
    ]


@pytest.mark.parametrize(
    "lane,configured,launched",
    [
        ("master", ("low", "medium"), ("xhigh", "xhigh")),
        ("master", ("medium", "xhigh"), ("xhigh", "xhigh")),
        ("master", ("xhigh", "max"), ("xhigh", "xhigh")),
        ("eng", ("low", "medium"), ("low", "medium")),
    ],
)
def test_the_front_door_master_range_is_xhigh_whatever_the_swarm_range(
    lane: str, configured: tuple[str, str], launched: tuple[str, str]
) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min=configured[0], effort_max=configured[1])
    assert effort_range.bounds(config, lane, True) == launched


def test_spawn_hands_init_agent_the_swarm_effort_range(tmp_path):
    seen = {}

    def launch(argv, **kwargs):
        seen["env"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    from scripts.swarm.runtime import HerdrRuntime

    runtime = HerdrRuntime(home=tmp_path, run=launch, choose=lambda *_: ("claude", "open"))
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={},
        autonomy="delegate",
        effort_min="low",
        effort_max="medium",
    )
    runtime.spawn(config, "eng", "engineer@a1b2c3-0001", TASK)
    assert seen["env"]["AGENTIHOOKS_SWARM_EFFORT_RANGE"] == "low:medium"


def test_a_resumed_agent_relaunches_inside_the_range(tmp_path):
    from dataclasses import replace

    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee")
    config.lanes = {"eng": {"model": "fable", "effort": "max"}}
    runtime.resume(config, replace(agent, model="sonnet", effort="medium"), "you were restored")
    assert _passed(seen["runs"][0]) == ["--route", "a1", "--model", "sonnet", "--effort", "medium"]


def test_spawn_and_resume_take_the_swarm_range_not_the_default(tmp_path):
    from dataclasses import replace

    from scripts.swarm.runtime import HerdrRuntime

    seen = []

    def launch(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=launch, choose=lambda *_: ("claude", "open"))
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"eng": {"model": "fable", "effort": "xhigh"}},
        autonomy="delegate",
        effort_min="low",
        effort_max="xhigh",
    )
    runtime.spawn(config, "eng", "engineer@a1b2c3-0001", TASK)
    assert _passed(seen[-1]) == ["--model", "fable", "--effort", "xhigh"]
    resuming, _, agent, resumed = _resuming(tmp_path, "c0ffee")
    resuming.resume(config, replace(agent, model="sonnet", effort="low"), "you were restored")
    assert _passed(resumed["runs"][0]) == ["--route", "a1", "--model", "sonnet", "--effort", "low"]


@pytest.mark.parametrize(
    "agent,args,environ,expected",
    [
        ("claude", ["--effort", "max"], {"AGENTIHOOKS_SWARM_LANE": "eng"}, "high"),
        ("claude", ["--effort=low"], {"AGENTIHOOKS_SWARM_LANE": "eng"}, "medium"),
        ("claude", [], {"AGENTIHOOKS_SWARM_LANE": "eng", "AGENTIHOOKS_CLAUDE_EFFORT": "max"}, "high"),
        ("claude", [], {"AGENTIHOOKS_SWARM_LANE": "eng"}, "medium"),
        ("codex", ["-c", 'model_reasoning_effort="xhigh"'], {"AGENTIHOOKS_SWARM_LANE": "ci"}, "high"),
        (
            "codex",
            ["-c", 'model_reasoning_effort="xhigh"'],
            {"AGENTIHOOKS_SWARM_LANE": "ci", "AGENTIHOOKS_SWARM_EFFORT_RANGE": "low:xhigh"},
            "xhigh",
        ),
        (
            "claude",
            ["--effort", "max"],
            {"AGENTIHOOKS_SWARM_LANE": "eng", "AGENTIHOOKS_SWARM_EFFORT_RANGE": "low:xhigh"},
            "xhigh",
        ),
        ("claude", ["--effort", "max"], {}, "xhigh"),
    ],
)
def test_init_agent_clamps_a_swarm_lane_launch_into_the_range(
    tmp_path, capsys, monkeypatch, agent, args, environ, expected
):
    monkeypatch.setattr(init_agent, "_launch_command", lambda launcher, *a: ("linux", ["/usr/bin/term", str(launcher)]))
    rc = init_agent.main(
        ["--dir", str(tmp_path), "--agent", agent, "--host", "native", "--dry-run", "--", *args],
        {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "AGENTIHOOKS_SWARM_SPAWN": "1", **environ},
    )
    assert rc == 0
    fields = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines() if "=" in line)
    assert fields["effort"] == expected
    assert fields["claude_args"].count("effort") <= 1


def test_set_refuses_a_lane_effort_outside_the_range_and_names_it(env, capsys):  # noqa: F811
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    capsys.readouterr()
    assert run("sw", "set", "eng-effort=max") == 1
    assert "medium to high" in capsys.readouterr().err
    assert run("sw", "set", "ci-effort=max") == 1
    assert run("sw", "set", "eng-effort=low") == 1
    assert run("sw", "set", "eng-effort=high") == 0
    assert store.config("sw").lanes["eng"]["effort"] == "high"


def test_the_range_defaults_to_medium_and_high_and_widens_to_let_both_through(env, capsys):  # noqa: F811
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    config = store.config("sw")
    assert (config.effort_min, config.effort_max) == ("medium", "high")
    assert run("sw", "set", "effort-min=low", "effort-max=max") == 1
    assert run("sw", "set", "effort-min=low", "effort-max=xhigh") == 0
    assert run("sw", "set", "eng-effort=max") == 1
    assert run("sw", "set", "eng-effort=xhigh", "ci-effort=low") == 0
    config = store.config("sw")
    assert (config.effort_min, config.effort_max) == ("low", "xhigh")
    assert (config.lanes["eng"]["effort"], config.lanes["ci"]["effort"]) == ("xhigh", "low")
    capsys.readouterr()
    run("sw", "status")
    assert "effort low to xhigh" in capsys.readouterr().out.splitlines()[0]


@pytest.mark.parametrize("pairs", [["effort-min=high", "effort-max=medium"], ["effort-max=huge"], ["effort-min=7"]])
def test_set_refuses_an_unordered_or_unknown_range(env, pairs):  # noqa: F811
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    assert run("sw", "set", *pairs) == 1
    config = store.config("sw")
    assert (config.effort_min, config.effort_max) == ("medium", "high")


@pytest.mark.parametrize(
    "harness,effort,named",
    [
        ("codex", "max", "xhigh"),
        ("claude", "xhigh", "xhigh"),
        ("claude", "max", "xhigh"),
        ("codex", "xhigh", "xhigh"),
        ("codex", "medium", "medium"),
        ("codex", "turbo", "turbo"),
    ],
)
def test_an_effort_is_named_for_a_harness_by_its_rank(harness, effort, named):
    assert effort_range.named(harness, effort) == named


@pytest.mark.parametrize("effort,clamped", [("max", "xhigh"), ("xhigh", "xhigh"), ("low", "low")])
def test_a_codex_effort_clamps_inside_its_own_levels(effort, clamped):
    assert effort_range.clamp("codex", effort, ("low", "max")) == clamped


@pytest.mark.parametrize(
    "effort,clamped",
    [("low", "medium"), ("medium", "medium"), ("high", "high"), ("xhigh", "high"), ("max", "high")],
)
def test_every_claude_level_clamps_into_the_default_range(effort, clamped):
    assert effort_range.clamp("claude", effort, effort_range.DEFAULT) == clamped


def test_a_preserved_effort_above_the_range_is_lowered_on_the_launching_harness():
    from scripts.swarm import runtime

    chosen = {"model": "m", "effort": "max"}
    launched = runtime._model_args("codex", chosen, {}, ("medium", "xhigh"), preserve=True)
    assert launched == ["-m", "m", "-c", 'model_reasoning_effort="xhigh"']
    launched = runtime._model_args("claude", chosen, {}, ("medium", "xhigh"), preserve=True)
    assert launched == ["--model", "m", "--effort", "xhigh"]


def test_a_codex_name_sets_the_range_on_the_shared_scale(env):  # noqa: F811
    store, _, _ = env
    assert cli.EFFORT_KEYS == {"effort-min": "effort_min", "effort-max": "effort_max"}
    run("sw", "create", "--repo", "/repo")
    assert run("sw", "set", "effort-max=xhigh") == 0
    assert store.config("sw").effort_max == "xhigh"


def test_bare_pairs_route_to_set_by_their_key_alone(env):  # noqa: F811
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    assert run("sw", "eng-role=a=b", "autonomy=full") == 0
    config = store.config("sw")
    assert (config.autonomy, config.lanes["eng"]["role"]) == ("full", "a=b")
    assert run("sw", "autonomy=assist") == 0
    assert store.config("sw").autonomy == "assist"
    with pytest.raises(SystemExit):
        run("sw")


@pytest.fixture
def saved():
    import fakeredis

    from scripts.swarm.store import RedisStore

    return RedisStore(fakeredis.FakeRedis(decode_responses=True))


def test_a_swarm_stored_before_the_range_reads_the_default_and_keeps_its_lanes_editable(saved):
    saved.redis.hset(
        f"{KEY_ROOT}:swarm:old:config",
        mapping={
            "slug": "old",
            "repo": "/r",
            "max_eng": 1,
            "max_ci": 0,
            "state": "paused",
            "lanes": '{"eng": {"effort": "max"}}',
        },
    )
    config = saved.config("old")
    assert (config.effort_min, config.effort_max) == ("medium", "high")
    assert saved.update("old", max_eng=3).max_eng == 3
    with pytest.raises(SwarmError, match="lane eng effort max is outside the swarm effort range medium to high"):
        saved.update("old", lanes={"eng": {"effort": "max"}})


def test_store_update_checks_and_normalises_the_range(saved):
    saved.create(SwarmConfig("sw", "/r", 1, 0))
    config = saved.update("sw", effort_min="low", effort_max="xhigh")
    assert (config.effort_min, config.effort_max) == ("low", "xhigh")
    assert saved.config("sw").effort_max == "xhigh"
    assert saved.update("sw", effort_min="xhigh").effort_min == "xhigh"
    config = saved.update("sw", effort_min="low")
    with pytest.raises(SwarmError, match="effort-min high is above effort-max medium"):
        saved.update("sw", effort_min="high", effort_max="medium")
    with pytest.raises(SwarmError, match="one of low, medium, high, xhigh; nobody runs at max"):
        saved.update("sw", effort_max="huge")
    with pytest.raises(SwarmError, match="nobody runs at max"):
        saved.update("sw", effort_max="max")
    assert (saved.config("sw").effort_min, saved.config("sw").effort_max) == ("low", "xhigh")


def test_store_create_refuses_an_out_of_range_lane_and_stores_nothing(saved):
    with pytest.raises(SwarmError, match="lane ci effort low is outside the swarm effort range medium to high"):
        saved.create(SwarmConfig("sw", "/r", 1, 0, lanes={"ci": {"effort": "low"}}))
    assert saved.slugs() == [] and not saved.redis.exists(f"{KEY_ROOT}:swarm:sw:config")


def test_create_refuses_a_template_lane_effort_outside_the_range(env, tmp_path, monkeypatch, capsys):  # noqa: F811
    import json

    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    (tmp_path / "swarm-templates").mkdir()
    lanes = {"eng": {"effort": "max"}}
    (tmp_path / "swarm-templates" / "hot.json").write_text(json.dumps({"name": "hot", "lanes": lanes}))
    assert run("sw", "create", "--repo", "/repo", "--template", "hot") == 1
    assert "outside the swarm effort range medium to high" in capsys.readouterr().err
    assert store.slugs() == []


def test_set_reports_the_range_takes_bare_pairs_and_a_one_level_range(env, capsys):  # noqa: F811
    import json

    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    capsys.readouterr()
    assert run("sw", "effort-min=high", "max-eng-agents=3") == 0
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (out["effort_min"], out["effort_max"], out["max_eng"]) == ("high", "high", 3)
    assert run("sw", "effort-max=xhigh") == 0
    assert store.config("sw").effort_max == "xhigh"


def test_set_names_every_key_it_takes_and_every_level(env, capsys):  # noqa: F811
    run("sw", "create", "--repo", "/repo")
    capsys.readouterr()
    assert run("sw", "set", "colour=red") == 1
    err = capsys.readouterr().err
    assert "set takes max-agents, max-eng-agents, max-ci-agents, " in err
    assert (
        "autonomy=manual|assist|delegate|full, effort-min=E, effort-max=E, claude-model=M, codex-model=M, "
        "scaling=auto|manual|quota, "
        "load-high=N, load-low=N, memory-per-agent=MB, swap-full-share=N, swap-floor=MB, codex-inbox-transport=legacy|app_server "
        "or eng-role, "
    ) in err
    assert run("sw", "set", "effort-min=huge") == 1
    assert "one of low, medium, high, xhigh; nobody runs at max" in capsys.readouterr().err


def test_a_lane_without_an_effort_passes_the_range():
    assert effort_range.refusal(effort_range.DEFAULT, {"eng": {}, "ci": {"effort": "auto"}}) is None


@pytest.mark.parametrize(
    "agent,args,expected",
    [
        (
            "claude",
            ["--effort", "xhigh", "--model", "opus", "--resume", "c0"],
            ["--model", "opus", "--resume", "c0", "--effort", "high"],
        ),
        ("claude", ["--name", "x", "--effort=low"], ["--name", "x", "--effort", "medium"]),
        (
            "codex",
            ["-c", 'model_reasoning_effort="xhigh"', "-c", "other=1", "-m", "g"],
            ["-c", "other=1", "-m", "g", "-c", 'model_reasoning_effort="high"'],
        ),
        (
            "codex",
            ["model_reasoning_effort=low", "resume", "-c"],
            ["resume", "-c", "-c", 'model_reasoning_effort="medium"'],
        ),
    ],
)
def test_launch_args_keep_every_other_arg_and_carry_one_clamped_effort(agent, args, expected):
    environ = {"AGENTIHOOKS_SWARM_LANE": "eng"}
    assert effort_range.launch_args(agent, args, environ) == expected
    assert effort_range.launch_args(agent, args, {}) == args


@pytest.mark.parametrize("handed", ["high:high", "high:xhigh"])
def test_launch_args_lift_a_master_launch_to_the_high_floor_it_is_handed(handed):
    environ = {"AGENTIHOOKS_SWARM_LANE": "master", effort_range.VARIABLE: handed}
    assert effort_range.launch_args("claude", ["--effort", "medium"], environ) == ["--effort", "high"]
