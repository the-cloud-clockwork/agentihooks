import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_PROJECT_ROOT = Path(__file__).parent.parent


def _run_statusline(account: str = "", markers: tuple[str, ...] = ()) -> str:
    env = {name: value for name, value in os.environ.items() if not name.startswith(("AH_CC_TOKEN_", "AH_ROUTE_"))}
    env.pop("AGENTIHOOKS_ROUTE_ACCOUNT", None)
    if account:
        env["AGENTIHOOKS_ROUTE_ACCOUNT"] = account
    env.update(dict.fromkeys(markers, "1"))
    result = subprocess.run(
        [sys.executable, "-m", "hooks.statusline"],
        input=json.dumps(
            {
                "session_id": "statusline-account",
                "rate_limits": {
                    "five_hour": {"used_percentage": 19},
                    "seven_day": {"used_percentage": 27},
                },
            }
        ),
        capture_output=True,
        text=True,
        cwd=_PROJECT_ROOT,
        env=env,
    )
    assert result.returncode == 0
    return result.stdout


def test_statusline_shows_routed_account_slug():
    output = _run_statusline("alpha")
    plain = re.sub(r"\x1b\[[0-9;]*m", "", output)

    assert "session:" in output
    assert "weekly:" in output
    assert "account:" in output
    assert "alpha" in output
    assert "weekly:27% | account:alpha" in plain
    assert "  |  " not in plain


def test_statusline_shows_default_for_direct_authentication():
    output = _run_statusline()

    assert "account:" in output
    assert "default" in output


def test_statusline_names_the_master_login_account_instead_of_default():
    plain = re.sub(r"\x1b\[[0-9;]*m", "", _run_statusline(markers=("AH_ROUTE_INTERACTIVE_masterslug",)))

    assert "account:masterslug" in plain
    assert "default" not in plain


def test_the_account_slug_prefers_the_route_marker_over_a_stale_route_account(monkeypatch):
    from hooks import statusline

    for name in [name for name in os.environ if name.startswith(("AH_CC_TOKEN_", "AH_ROUTE_"))]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", "stale")
    monkeypatch.setenv("AH_ROUTE_INTERACTIVE_masterslug", "1")
    assert statusline._account_slug() == "masterslug"
    monkeypatch.delenv("AH_ROUTE_INTERACTIVE_masterslug")
    assert statusline._account_slug() == "stale"
    monkeypatch.delenv("AGENTIHOOKS_ROUTE_ACCOUNT")
    assert statusline._account_slug() == "default"


def test_statusline_names_selected_run_profile(monkeypatch, capsys):
    from hooks import statusline

    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "zz-selected")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "statusline-profile"})))
    statusline.main()
    plain = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)

    assert "agentihooks: zz-selected  settings:zz-selected" in plain


@pytest.mark.parametrize(
    "stamp,shown",
    [
        ({"chain": ["engineer", "brain"], "overlays": ["brain"]}, "overlay:brain"),
        ({"chain": ["anton", "brain", "router"], "overlays": ["brain", "router"]}, "overlay:brain,router"),
        ({"chain": ["engineer"], "overlays": []}, "overlay:none"),
        ({"chain": ["engineer", "brain"]}, "overlay:none"),
        (None, "overlay:none"),
    ],
)
def test_statusline_names_the_overlays_rendered_into_the_home(monkeypatch, capsys, tmp_path, stamp, shown):
    from hooks import config, statusline

    if stamp is not None:
        (tmp_path / ".agentihooks-render.json").write_text(json.dumps(stamp))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "BASE_CHANNELS", ("brain", "amygdala"))
    monkeypatch.setattr(config, "BRAIN_ENABLED", True)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "statusline-overlay"})))
    statusline.main()
    plain = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)

    assert f"  {shown}  channels:brain,amygdala" in plain


def test_statusline_shows_each_shared_login_holders_overlays(monkeypatch, capsys, tmp_path):
    from hooks import statusline
    from scripts import master_claude_login as login

    home = tmp_path / "login" / "claude"
    home.mkdir(parents=True)
    (home / ".agentihooks-render.json").write_text(json.dumps({"overlays": ["rig"]}))
    (home.parent / login.RENDERS).write_text(
        json.dumps(
            {
                "master@rig-1": {"chain": ["master", "rig"], "overlays": ["rig"]},
                "master@doctor-1": {"chain": ["master", "doctor"], "overlays": ["doctor"]},
            }
        )
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    for slug, other in (("doctor", "rig"), ("rig", "doctor")):
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", f"master@{slug}-1")
        monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
        statusline.main()
        plain = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
        assert f"overlay:{slug}  channels:" in plain
        assert f"overlay:{other}  channels:" not in plain


MODEL_PAYLOAD = {
    "session_id": "statusline-model",
    "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
    "effort": {"level": "high"},
}
SWARM_ENV = {"AGENTIHOOKS_SWARM": "proof-swarm", "AGENTIHOOKS_AGENT_NAME": "engineer@proof-1"}
SWARM_SESSION = "proof/session"
UNLOADED = (
    "redis",
    "scripts.swarm.hook_redis",
    "scripts.swarm.store",
    "hooks.context.swarm_heartbeat",
    "opentelemetry.sdk",
)


def _in_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in SWARM_ENV.items():
        monkeypatch.setenv(name, value)


def _refresh(monkeypatch: pytest.MonkeyPatch, effort: str) -> None:
    from hooks import statusline

    payload = {**MODEL_PAYLOAD, "session_id": SWARM_SESSION, "effort": {"level": effort}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    statusline.main()


def _write_report_marker(home: Path, effort: str, at: float) -> None:
    marker = home / "context_usage" / "proof_session.model"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps([*SWARM_ENV.values(), "claude-opus-5-5", effort]))
    os.utime(marker, (at, at))


@pytest.mark.parametrize("effort, shown", [({"level": "high"}, "| Opus 5.5 high\n"), (None, "| Opus 5.5\n")])
def test_statusline_shows_the_effort_beside_the_model(monkeypatch, capsys, effort, shown):
    from hooks import statusline

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({**MODEL_PAYLOAD, "effort": effort})))
    statusline.main()
    plain = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)

    assert shown in plain


@pytest.mark.parametrize(
    "model, effort, reported",
    [
        ({"id": "claude-opus-5-5", "display_name": "Opus 5.5"}, {"level": "high"}, [("claude-opus-5-5", "high")]),
        ({"id": "claude-opus-5-5", "display_name": "Opus 5.5"}, None, [("claude-opus-5-5", "")]),
        ({}, {"level": "high"}, []),
    ],
)
def test_the_statusline_reports_the_live_model_and_effort_to_the_swarm(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    model: dict[str, str],
    effort: dict[str, str] | None,
    reported: list[tuple[str, str]],
) -> None:
    from hooks import statusline
    from hooks.context import swarm_heartbeat

    seen = []
    monkeypatch.setattr(swarm_heartbeat, "report", lambda *args: seen.append(args))
    _in_swarm(monkeypatch)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({**MODEL_PAYLOAD, "model": model, "effort": effort})))
    statusline.main()

    assert seen == reported


@pytest.mark.feature("statusline-skips-swarm-imports")
@pytest.mark.parametrize("swarm", [True, False])
def test_a_refresh_whose_model_is_already_reported_loads_no_redis_swarm_store_or_otel_sdk(
    tmp_path: Path, swarm: bool
) -> None:
    home = tmp_path / "agentihooks"
    _write_report_marker(home, "high", time.time())
    env = {**os.environ, "AGENTIHOOKS_HOME": str(home), **(SWARM_ENV if swarm else {})}
    env.pop("REDIS_URL", None)
    payload = {
        **MODEL_PAYLOAD,
        "session_id": SWARM_SESSION,
        "context_window": {"context_window_size": 200000, "used_percentage": 25},
    }
    code = (
        "import io, json, sys\n"
        f"sys.stdin = io.StringIO({json.dumps(payload)!r})\n"
        "from hooks import statusline\n"
        "statusline.main()\n"
        f"print(json.dumps([name for name in {UNLOADED!r} if name in sys.modules]))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=_PROJECT_ROOT, env=env
    )

    assert json.loads(done.stdout.splitlines()[-1]) == []


@pytest.mark.feature("statusline-skips-swarm-imports")
def test_a_swarm_session_reports_its_model_again_only_when_the_report_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks.context import swarm_heartbeat

    seen = []
    monkeypatch.setattr(swarm_heartbeat, "report", lambda *args: seen.append(args) or True)
    _in_swarm(monkeypatch)
    for effort in ("high", "high", "low", "low"):
        _refresh(monkeypatch, effort)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@proof-2")
    _refresh(monkeypatch, "low")

    assert seen == [("claude-opus-5-5", "high"), ("claude-opus-5-5", "low"), ("claude-opus-5-5", "low")]


@pytest.mark.feature("statusline-skips-swarm-imports")
def test_a_failed_model_report_is_sent_again_on_the_next_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import swarm_heartbeat

    seen = []

    def report(*args: object) -> bool:
        seen.append(args)
        if len(seen) == 1:
            raise ConnectionError("swarm redis refused the connection")
        return len(seen) == 3

    monkeypatch.setattr(swarm_heartbeat, "report", report)
    _in_swarm(monkeypatch)
    for _ in range(4):
        _refresh(monkeypatch, "high")

    assert len(seen) == 3


@pytest.mark.feature("statusline-skips-swarm-imports")
@pytest.mark.parametrize("left_s, reports", [(0, 1), (60, 0)])
def test_a_model_report_is_sent_again_once_the_last_one_is_a_window_old(
    monkeypatch: pytest.MonkeyPatch, left_s: int, reports: int
) -> None:
    from hooks import config
    from hooks.context import swarm_heartbeat

    seen = []
    now = 1_800_000_000
    monkeypatch.setattr(swarm_heartbeat, "report", lambda *args: seen.append(args) or True)
    monkeypatch.setattr(time, "time", lambda: float(now))
    _in_swarm(monkeypatch)
    _write_report_marker(config.AGENTIHOOKS_HOME, "high", now - 600 + left_s)
    _refresh(monkeypatch, "high")

    assert len(seen) == reports


@pytest.mark.feature("statusline-skips-swarm-imports")
def test_an_unreadable_model_report_marker_is_reported_over(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from hooks.context import swarm_heartbeat

    seen = []
    monkeypatch.setattr(swarm_heartbeat, "report", lambda *args: seen.append(args) or True)
    _in_swarm(monkeypatch)
    _write_report_marker(config.AGENTIHOOKS_HOME, "high", time.time())
    marker = config.AGENTIHOOKS_HOME / "context_usage" / "proof_session.model"
    marker.write_text("{")
    _refresh(monkeypatch, "high")
    _refresh(monkeypatch, "high")

    assert len(seen) == 1
    assert json.loads(marker.read_text()) == [*SWARM_ENV.values(), "claude-opus-5-5", "high"]


@pytest.mark.parametrize("branch", ["coverage-branch", ""])
def test_statusline_branch_display_ignores_working_directory(monkeypatch, tmp_path, capsys, branch):
    from hooks import statusline

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(statusline, "_git_branch", lambda: branch)
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    statusline.main()

    output = capsys.readouterr().out
    if branch:
        assert f"{statusline._MAGENTA}{branch}{statusline._RESET}\n" in output
    else:
        assert "coverage-branch" not in output


_FIRST_PONG_WINDOW = {
    "used_percentage": 8,
    "context_window_size": 1000000,
    "current_usage": {
        "input_tokens": 2,
        "cache_creation_input_tokens": 48916,
        "cache_read_input_tokens": 21846,
        "output_tokens": 5,
    },
}


@pytest.mark.feature("context-tokens-as-counted")
@pytest.mark.parametrize(
    "window,shown",
    [
        (_FIRST_PONG_WINDOW, "70K/1.0M"),
        ({**_FIRST_PONG_WINDOW, "current_usage": None}, "80K/1.0M"),
        ({"used_percentage": 8, "context_window_size": 1000000}, "80K/1.0M"),
    ],
)
def test_the_status_line_shows_the_tokens_the_harness_counted_not_its_rounded_percent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], window: dict, shown: str
) -> None:
    from hooks import statusline

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(statusline, "_git_branch", lambda: "")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"context_window": window})))
    statusline.main()

    output = capsys.readouterr().out
    assert f"ctx:{statusline._RESET} {shown}" in output
    assert f"{statusline._BOLD}8%{statusline._RESET}" in output


@pytest.mark.feature("context-tokens-as-counted")
def test_the_context_gauge_gets_the_tokens_the_harness_counted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import hooks.config
    import hooks.context.context_usage as context_usage
    from hooks import statusline
    from hooks.observability import token_monitor

    sent: list[dict] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(hooks.config, "TOKEN_MONITOR_ENABLED", True)
    monkeypatch.setattr(token_monitor, "update_context_metrics", lambda payload: sent.append(payload["context_window"]))
    monkeypatch.setattr(statusline, "_git_branch", lambda: "")
    monkeypatch.setattr(statusline, "_report_session_model", lambda *args: None)
    payload = {"session_id": "gauge-session", "context_window": _FIRST_PONG_WINDOW}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    statusline.main()

    assert sent == [{"used": 70764, "remaining": 929236}]
