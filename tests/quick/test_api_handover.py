import json
import os
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from scripts import herdr_host, init_agent
from scripts.quick import cli, recovery, registry

pytestmark = pytest.mark.unit

BASE = "ANTHROPIC_BASE_URL"
TOKEN = "ANTHROPIC_AUTH_TOKEN"
KEY = "ANTHROPIC_API_KEY"
HEADERS = "ANTHROPIC_CUSTOM_HEADERS"
CALLER = {BASE: "https://gateway.invalid/caller", TOKEN: "dummy word of the caller"}
STUB = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
seen = {k: v for k, v in os.environ.items() if k.startswith("ANTHROPIC_")}
folder = Path(os.environ["SEEN_FOLDER"])
files = {str(p): p.read_text() for p in (folder.parent / "runtime").rglob("*") if p.is_file()}
(folder / (Path(sys.argv[0]).name + ".json")).write_text(json.dumps({"env": seen, "files": files}))
if len(sys.argv) > 1 and sys.argv[1].endswith(".route"):
    Path(sys.argv[1]).write_text("status=routed\\naccount=api\\nplacement=forced\\n")
"""


class Pane:
    """A herdr pane whose shell holds ``own``: it runs what herdr is asked to run and records every argument list."""

    def __init__(self, folder: Path, own: Mapping[str, str]) -> None:
        self.folder, self.own = folder, own
        self.calls: list[list[str]] = []
        self.modes: list[tuple[int, int]] = []
        self.failure = ""

    def handed(self) -> list[Path]:
        return list((self.folder / "runtime").rglob("*.apienv"))

    def cli(self, args: list[str], environ: dict[str, str]) -> dict[str, object]:
        self.calls.append(args)
        if args[:2] == ["pane", "get"]:
            return {"pane": {"workspace_id": "w1", "tab_id": "t1", "pane_id": args[2]}}
        if args[:2] != ["pane", "run"]:
            return {}
        self.modes += [(stat.S_IMODE(p.stat().st_mode), stat.S_IMODE(p.parent.stat().st_mode)) for p in self.handed()]
        if self.failure == "raises":
            raise herdr_host.HerdrError("the pane is gone")
        if self.failure == "silent":
            return {}
        shell = {
            "HOME": str(self.folder),
            "PATH": os.environ["PATH"],
            "SEEN_FOLDER": str(self.folder / "seen"),
            **self.own,
        }
        subprocess.run(["bash", "-c", args[3]], env=shell, check=False, timeout=60, stdin=subprocess.DEVNULL)
        return {}

    def seen(self, name: str) -> dict[str, dict[str, str]]:
        found: dict[str, dict[str, str]] = json.loads((self.folder / "seen" / f"{name}.json").read_text())
        return found


def _pane(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, own: Mapping[str, str]) -> Pane:
    pane = Pane(tmp_path, own)
    (tmp_path / "seen").mkdir()
    for name in ("harness", "left"):
        (tmp_path / name).write_text(STUB)
        (tmp_path / name).chmod(0o755)

    def command(spec: init_agent.AgentSpec, report: Path, *args: object) -> tuple[list[str], str]:
        return [str(tmp_path / "harness"), str(report)], ""

    monkeypatch.setattr(herdr_host, "binary", lambda: None)
    monkeypatch.setattr(herdr_host, "_cli", pane.cli)
    monkeypatch.setattr("scripts.profile_telemetry.installed_langfuse_env", lambda target: {})
    monkeypatch.setattr("scripts.launch_admission.check", lambda *args, **kwargs: True)
    monkeypatch.setattr(init_agent, "_agent_command", command)
    monkeypatch.setattr(init_agent, "_names_pane", lambda *args: False)
    monkeypatch.setattr(init_agent, "LAUNCH_GRACE_S", 0)
    monkeypatch.setattr(init_agent.agent_choice, "choose", lambda requested, environ: ("claude", "rotation"))
    return pane


def _start(tmp_path: Path, caller: Mapping[str, str], *extra: str) -> int:
    env = {
        "HOME": str(tmp_path),
        "XDG_RUNTIME_DIR": str(tmp_path / "runtime"),
        "PATH": os.environ["PATH"],
        "SHELL": str(tmp_path / "left"),
        **caller,
    }
    place = ("--host", "herdr", "--pane", "w1:p2", "--dir", str(tmp_path), "--name", "seat", "--prompt", "seed")
    return init_agent.main([*place, "--start-timeout", "0.5", "--route-timeout", "0.5", *extra], env)


@pytest.mark.feature("quick-api-handover")
def test_a_seat_in_mode_api_gets_the_values_its_caller_runs_on_and_they_stand_nowhere_else(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    pane = _pane(monkeypatch, tmp_path, {})
    handed = {
        **CALLER,
        HEADERS: "x-team: it's ours\nx-more: $HOME",
        "ANTHROPIC_MODEL": "dummy-model",
        "ANTHROPIC_SMALL_FAST_MODEL": "dummy-fast",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "dummy-opus",
    }
    assert _start(tmp_path, {**handed, "ANTHROPIC_VERTEX_PROJECT_ID": "other"}, "--auth", "api") == 0
    at_start = pane.seen("harness")
    assert at_start["env"] == handed
    assert pane.modes == [(0o600, 0o700)]
    assert pane.handed() == []
    printed = "".join(capfd.readouterr())
    for value in handed.values():
        assert value not in json.dumps(pane.calls)
        assert value not in printed
        assert not [name for name, text in at_start["files"].items() if value in text]
    kept = [p for p in tmp_path.rglob("*") if p.is_file() and p.parent.name != "seen"]
    assert kept and not [p for p in kept if CALLER[TOKEN].encode() in p.read_bytes()]


@pytest.mark.feature("quick-api-handover")
def test_the_shell_left_in_the_pane_holds_none_of_the_handed_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pane = _pane(monkeypatch, tmp_path, {})
    assert _start(tmp_path, {**CALLER, "ANTHROPIC_MODEL": "dummy-model"}, "--auth", "api") == 0
    assert pane.seen("left")["env"] == {}


@pytest.mark.feature("quick-api-handover")
def test_a_pane_that_has_its_own_endpoint_and_token_keeps_both(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    own = {BASE: "https://gateway.invalid/pane", TOKEN: "dummy word of the pane"}
    pane = _pane(monkeypatch, tmp_path, own)
    assert _start(tmp_path, {**CALLER, HEADERS: "x-team: caller"}, "--auth", "api") == 0
    assert pane.seen("harness")["env"] == own
    assert pane.seen("left")["env"] == own
    assert pane.handed() == []


@pytest.mark.feature("quick-api-handover")
@pytest.mark.parametrize(
    "own",
    [
        {KEY: "dummy key of the pane"},
        {TOKEN: "dummy word of the pane", HEADERS: "x-team: pane"},
        {BASE: "https://gateway.invalid/pane"},
    ],
    ids=["key-alone", "token-alone", "endpoint-alone"],
)
def test_a_pane_with_half_a_set_never_mixes_it_with_the_callers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, own: dict[str, str]
) -> None:
    pane = _pane(monkeypatch, tmp_path, own)
    assert _start(tmp_path, CALLER, "--auth", "api") == 0
    assert pane.seen("harness")["env"] == CALLER


@pytest.mark.feature("quick-api-handover")
def test_a_pane_with_its_own_key_keeps_it_when_the_caller_runs_on_a_plain_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pane = _pane(monkeypatch, tmp_path, {KEY: "dummy key of the pane"})
    assert _start(tmp_path, {KEY: "dummy key of the caller"}, "--auth", "api") == 0
    assert pane.seen("harness")["env"] == {KEY: "dummy key of the pane"}


@pytest.mark.feature("quick-api-handover")
def test_an_env_file_of_the_operator_does_not_replace_the_callers_endpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pane = _pane(monkeypatch, tmp_path, {})
    (tmp_path / ".agentihooks").mkdir()
    (tmp_path / ".agentihooks" / ".env").write_text(f"{BASE}=https://gateway.invalid/file\n")
    assert _start(tmp_path, CALLER, "--auth", "api") == 0
    assert pane.seen("harness")["env"] == CALLER


@pytest.mark.feature("quick-api-handover")
@pytest.mark.parametrize("failure", ["raises", "silent"])
def test_a_launch_that_fails_or_times_out_leaves_no_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    pane = _pane(monkeypatch, tmp_path, {})
    pane.failure = failure
    assert _start(tmp_path, CALLER, "--auth", "api") == 2
    assert pane.modes == [(0o600, 0o700)]
    assert pane.handed() == []


@pytest.mark.feature("quick-api-handover")
def test_a_dry_run_writes_no_values(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pane = _pane(monkeypatch, tmp_path, {})
    assert _start(tmp_path, CALLER, "--auth", "api", "--dry-run") == 0
    assert pane.handed() == [] and pane.modes == []


@pytest.mark.feature("quick-api-handover")
@pytest.mark.parametrize("mode", [["--auth", "default"], ["--auth", "named:alpha"], ["--routed-only"], []])
def test_every_other_mode_gets_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: list[str]) -> None:
    pane = _pane(monkeypatch, tmp_path, {})
    assert _start(tmp_path, {**CALLER, "AH_CC_TOKEN_alpha": "unused"}, *mode) == 0
    assert pane.seen("harness")["env"] == {}
    assert pane.modes == []


@pytest.mark.feature("quick-api-handover")
def test_a_codex_agent_and_a_caller_without_an_endpoint_get_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pane = _pane(monkeypatch, tmp_path, {})
    assert _start(tmp_path, CALLER, "--auth", "api", "--agent", "codex") == 0
    assert pane.seen("harness")["env"] == {}
    assert _start(tmp_path, {"ANTHROPIC_MODEL": "dummy-model"}, "--auth", "api") == 0
    assert pane.seen("harness")["env"] == {}
    assert pane.modes == []


class BusyPanes:
    def __init__(self, environ: dict[str, str]) -> None:
        self.environ = environ

    def bare(self, pane_id: str) -> bool:
        return False

    def status(self, pane_id: str) -> str:
        return "idle"


@pytest.mark.feature("quick-api-handover")
def test_status_names_the_masters_pane_for_an_api_seat_that_is_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seats = (
        registry.Seat(1, "master", "w1:p1", "claude", "q-master"),
        registry.Seat(2, "eng-1", "w1:p2", "claude", "q-eng-1", state=registry.PENDING, auth="api"),
        registry.Seat(3, "eng-2", "w1:p3", "claude", "q-eng-2", state=registry.READY, auth="api"),
        registry.Seat(4, "eng-3", "w1:p4", "claude", "q-eng-3", state=registry.PENDING),
    )
    swarm = registry.Swarm("q", str(tmp_path), seats)
    monkeypatch.setattr(cli, "_member", lambda environ: recovery.Member(tmp_path, swarm, seats[0]))
    monkeypatch.setattr(cli.tick, "LiveHerdr", BusyPanes)
    assert cli.main(["status"], {**CALLER, "HOME": str(tmp_path)}) == 0
    out = capsys.readouterr().out
    rows = {row["seat"]: row for row in map(json.loads, out.splitlines())}
    assert [name for name, row in rows.items() if "api_start" in row] == ["eng-1"]
    told = rows["eng-1"]["api_start"]
    assert "master's pane" in told and told.endswith(recovery.restart(tmp_path, seats[1]))
    assert CALLER[TOKEN] not in out


@pytest.mark.feature("quick-api-handover")
def test_the_notices_of_a_failed_start_send_only_an_api_seat_to_the_masters_pane(tmp_path: Path) -> None:
    api = registry.Seat(2, "eng-1", "w1:p2", "claude", "q-eng-1", auth="api")
    routed = registry.Seat(3, "eng-2", "w1:p3", "claude", "q-eng-2")
    for text in (recovery.notice, recovery.stopped):
        assert "run this in the master's pane" in text(tmp_path, api, "why")
        assert "in any other shell" not in text(tmp_path, api, "why")
        assert "run this here or in any other shell" in text(tmp_path, routed, "why")
