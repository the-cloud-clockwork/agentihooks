"""An expert launched on Fable runs on Fable or its start is refused by name; another lane's swap is recorded."""

import os
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import claude_quota_balancer as quota
from scripts import init_agent, install
from scripts.hive import account_slots
from scripts.routing import reservation
from scripts.swarm.runtime import HerdrRuntime, parse_fields
from tests.swarm import profile_fixture

pytestmark = pytest.mark.unit

HOUR = 3600
PROMPT = "Work the mission; never pass --model yourself."
ASKED = ["--model", "fable", "--effort", "xhigh", "--", PROMPT]


def reading(account: str, fable: float | None, error: str = "") -> quota.ProbeResult:
    reset = int(time.time()) + HOUR
    if error:
        return quota.ProbeResult(account, "error", "ERROR", None, quota.QuotaWindow(), quota.QuotaWindow(), error=error)
    return quota.ProbeResult(
        account,
        "rejected" if fable == 100 else "allowed",
        "LIMIT" if fable == 100 else "NORMAL",
        80,
        quota.QuotaWindow(),
        quota.QuotaWindow(20, reset),
        quota.QuotaWindow(fable, reset),
    )


class Launch:
    """One launch through the real command: which accounts were probed for Fable, what ran and what was reported."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.fable: dict[str, float | str] = {"one": 10, "two": 10}
        self.probed: list[str] = []
        self.commands: list[list[str]] = []
        self.accounts: list[str] = []

    def probe(self, credentials: list[quota.Credential], model: str, *rest: Any) -> list[quota.ProbeResult]:
        if model != "fable":
            return [reading(credential.account, None) for credential in credentials]
        self.probed += [credential.account for credential in credentials]
        return [self.found(credential.account) for credential in credentials]

    def found(self, account: str) -> quota.ProbeResult:
        value = self.fable[account]
        return reading(account, None, value) if isinstance(value, str) else reading(account, value)

    def cached(self, account: str, fable: float, age: float) -> None:
        path = self.home / "claude-router-cache.json"
        entry = {"observed_at": time.time() - age, "result": quota._result_data(reading(account, fable))}  # pyright: ignore[reportPrivateUsage]
        quota._write_cache(path, {"version": 1, "modes": {"fable": {"accounts": {f"AH_CC_TOKEN_{account}": entry}}}})  # pyright: ignore[reportPrivateUsage]

    def execute(self, harness: str, account: str, env: dict[str, str], invoke: Callable[..., Any], **_: Any) -> Any:
        self.accounts.append(account)
        return invoke(dict(env))

    def run(self, route: str = "one", args: list[str] | None = None) -> dict[str, str]:
        report = self.home / "launch.route"
        named = ["--route", route] if route else []
        install.cmd_claude(["--agentihooks-report", str(report), *named, *(args or ASKED)])
        return init_agent._read_route_report(report)  # pyright: ignore[reportPrivateUsage]

    def refused(self, route: str = "one") -> dict[str, str]:
        with pytest.raises(SystemExit) as ended:
            self.run(route)
        assert ended.value.code == 3
        assert self.commands == []
        return init_agent._read_route_report(self.home / "launch.route")  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def launch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Launch:
    made = Launch(tmp_path)
    environ = {
        "HOME": str(tmp_path),
        "AGENTIHOOKS_HOME": str(tmp_path),
        "CLAUDE_CONFIG_DIR": str(tmp_path),
        "AGENTIHOOKS_SWARM_LANE": "expert",
        "AH_CC_TOKEN_one": "value-one",
        "AH_CC_TOKEN_two": "value-two",
    }
    monkeypatch.setattr(os, "environ", environ)
    monkeypatch.setattr(os, "execvpe", lambda binary, argv, env: made.commands.append(argv))
    monkeypatch.setattr(quota, "probe_credentials", made.probe)
    monkeypatch.setattr(quota.operator_env, "block_tokens", lambda: {})
    monkeypatch.setattr(quota.operator_env, "files", lambda env: [])
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, env: reservation.SlotGate(harness, frozenset()))
    monkeypatch.setattr("hooks.context.account_sessions.sessions_by_account", lambda: {})
    monkeypatch.setattr(account_slots, "execute", made.execute)
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: name)
    monkeypatch.setattr("scripts.routing.launch_preference.resolve", lambda *args: "")
    monkeypatch.setattr("scripts.routing.launch_preference.remember_if", lambda *args: None)
    return made


def model_of(command: list[str]) -> str:
    """The model Claude Code reads: its flags end at the separator before the prompt."""
    flags = command[: command.index("--")]
    return flags[flags.index("--model") + 1] if "--model" in flags else ""


@pytest.mark.feature("expert-runs-on-fable")
def test_a_replaced_model_stays_ahead_of_the_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, launch: Launch
) -> None:
    environ = {"CLAUDE_CONFIG_DIR": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path), "AGENTIHOOKS_SWARM_LANE": "eng"}
    assert quota.model_launch_args(ASKED, "one", environ) == ["--effort", "xhigh", "--model", "opus", "--", PROMPT]
    assert quota.requested_model(["--model", "opus", "--", "--model", "fable"], tmp_path / "none.json", {}) == "opus"
    assert quota.requested_model(["--", "--model=fable"], tmp_path / "none.json", {}) == ""


@pytest.mark.feature("expert-runs-on-fable")
@pytest.mark.parametrize("held", ["missing", "old"])
def test_an_expert_reads_a_missing_or_old_fable_reading_again_and_runs_on_fable(launch: Launch, held: str) -> None:
    if held == "old":
        launch.cached("one", 10, HOUR)
    report = launch.run()
    assert launch.probed == ["one"]
    assert [model_of(command) for command in launch.commands] == ["fable"]
    assert (report["status"], report["account"]) == ("routed", "one")
    assert "model_swap" not in report


@pytest.mark.feature("expert-runs-on-fable")
def test_an_expert_with_a_fresh_reading_asks_no_probe(launch: Launch) -> None:
    launch.cached("one", 10, 5)
    launch.run()
    assert launch.probed == []
    assert model_of(launch.commands[0]) == "fable"


@pytest.mark.feature("expert-runs-on-fable")
@pytest.mark.parametrize("state", [100, "probe timed out after 25s"])
def test_an_expert_moves_to_the_next_account_when_the_first_cannot_run_fable(
    launch: Launch, state: float | str
) -> None:
    launch.fable["one"] = state
    report = launch.run()
    assert (report["status"], report["account"]) == ("routed", "two")
    assert launch.accounts == ["two"]
    assert [model_of(command) for command in launch.commands] == ["fable"]


@pytest.mark.feature("expert-runs-on-fable")
def test_an_expert_that_moves_account_gives_back_the_slot_of_the_first(
    monkeypatch: pytest.MonkeyPatch, launch: Launch
) -> None:
    given: list[tuple[str, ...]] = []
    monkeypatch.setattr(account_slots, "release", lambda *slot: given.append(slot))
    os.environ.update({account_slots.HIVE_ENV: "hive-1", account_slots.EXECUTION_ENV: "run-1"})
    launch.fable["one"] = 100
    launch.run()
    assert given == [("hive-1", "run-1", "claude", "one")]


@pytest.mark.feature("expert-runs-on-fable")
@pytest.mark.parametrize("route", ["one", ""])
def test_an_expert_is_refused_by_name_when_no_account_can_run_fable(launch: Launch, route: str) -> None:
    launch.fable = {"one": 100, "two": 100}
    report = launch.refused(route)
    assert report["status"] == "failed"
    assert report["error"].startswith("no Claude account can run Fable for this expert")
    if route:
        assert "one: Fable week exhausted; reset " in report["error"]


@pytest.mark.feature("expert-runs-on-fable")
def test_an_account_its_quota_line_closes_is_not_called_out_of_fable(
    monkeypatch: pytest.MonkeyPatch, launch: Launch
) -> None:
    def closed(*_: Any) -> Any:
        raise quota.RoutingError("the master keeps its week", [reading("one", 10)])

    monkeypatch.setattr(quota, "forced", closed)
    assert launch.refused() == {"status": "failed", "error": "the master keeps its week"}


@pytest.mark.feature("expert-runs-on-fable")
def test_another_lane_still_falls_back_and_reports_the_swap(launch: Launch) -> None:
    os.environ["AGENTIHOOKS_SWARM_LANE"] = "eng"
    report = launch.run()
    assert launch.probed == []
    assert model_of(launch.commands[0]) == "opus"
    assert report["model_swap"] == "fable to opus: Fable reading unknown; reset unknown"


@pytest.mark.feature("expert-runs-on-fable")
def test_a_sub_agent_of_an_expert_still_falls_back(launch: Launch) -> None:
    from hooks.context import quota_usage

    launch.cached("one", 100, 5)
    environ = {**os.environ, "AGENTIHOOKS_ROUTE_ACCOUNT": "one"}
    payload = {"tool_name": "Agent", "tool_input": {"model": "fable"}}
    assert quota_usage.model_tool_rewrite(payload, environ) == {"model": "opus"}


@pytest.mark.feature("expert-runs-on-fable")
def test_an_expert_on_a_login_no_probe_reads_keeps_fable_until_its_week_is_spent(launch: Launch) -> None:
    environ = dict(os.environ)
    assert quota.model_launch_args(ASKED, "default", environ) is ASKED
    launch.cached("one", 100, 5)
    with pytest.raises(quota.RoutingError, match="one: Fable week exhausted"):
        quota.model_launch_args(ASKED, "one", environ)


@pytest.mark.feature("expert-runs-on-fable")
def test_the_swap_reaches_the_record_the_swarm_keeps(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    swap = "fable to opus: Fable week exhausted; reset 2026-12-28 05:00 UTC"
    started = f"status=started\nroute_status=routed\npane_id=w2:p9\naccount=a1\nmodel_swap={swap}\n"

    def run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=profile_fixture.validated(argv, started), stderr="")

    config = SimpleNamespace(
        slug="sw", repo=str(tmp_path), code="a1b2c3", compact_limit=0, autonomy="delegate", lanes={}
    )
    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda requested, environ: ("claude", "open"))
    task = {"id": "expert-1", "title": "Mission", "seat": "expert-1@sw", "profile": "expert", "hive_opening": "Go."}
    placed = runtime.spawn(config, "expert", "expert@a1b2c3-0001", {**task, "requires_harness": "claude"})
    assert placed.profile_decision["model_swap"] == swap


@pytest.mark.feature("expert-runs-on-fable")
def test_init_agent_passes_the_swap_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any) -> None:
    def start(launcher: Path, *args: Any) -> list[str]:
        init_agent._started_marker(launcher).touch()  # pyright: ignore[reportPrivateUsage]
        launcher.with_suffix(".route").write_text("status=routed\naccount=a\nmodel_swap=fable to opus: spent\n")
        return []

    monkeypatch.setattr(init_agent, "_start_herdr", start)
    monkeypatch.setattr(init_agent.agent_choice, "choose", lambda *args: ("claude", "explicit"))
    monkeypatch.setattr(init_agent.claude_trust, "ensure_trusted", lambda *args: ("trusted", ""))
    argv = ["--host", "herdr", "--agent", "claude", "--dir", str(tmp_path)]
    init_agent.main(argv, {"XDG_RUNTIME_DIR": str(tmp_path / "runtime"), "HOME": str(tmp_path)})
    assert parse_fields(capsys.readouterr().out)["model_swap"] == "fable to opus: spent"
