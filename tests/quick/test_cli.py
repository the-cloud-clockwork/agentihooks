import json
from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.lifecycle import handoff_close
from scripts import herdr_host
from scripts.quick import cli, guard, member, paths, registry, room, seeds, tick

pytestmark = pytest.mark.unit


class FakePanes:
    def __init__(self, directory: Path, environ: dict[str, str]) -> None:
        self.rects = {"w1:p1": (0, 160)}

    def split(self, pane_id: str, ratio: float) -> str:
        x, width = self.rects[pane_id]
        kept = round(width * ratio)
        new = f"w1:p{len(self.rects) + 1}"
        self.rects[pane_id], self.rects[new] = (x, kept), (x + kept, width - kept)
        return new

    def columns(self, pane_id: str) -> dict[str, tuple[int, int]]:
        return dict(self.rects)


class IdleHerdr:
    prompts: list[tuple[str, str]] = []

    def status(self, pane_id: str) -> str:
        return "idle"

    def typed(self, pane_id: str) -> str:
        return ""

    def bare(self, pane_id: str) -> bool:
        return False

    def screen(self, pane_id: str) -> str:
        return ""

    def prompt(self, pane_id: str, text: str) -> bool:
        IdleHerdr.prompts.append((pane_id, text))
        return True


@pytest.fixture
def launched() -> list[str]:
    return []


@pytest.fixture
def quick_env(monkeypatch, tmp_path, launched) -> dict[str, str]:
    def start_all(folder: Path, swarm: registry.Swarm, environ: dict[str, str]) -> dict[str, int]:
        launched.extend(seat.seat for seat in swarm.seats[1:])
        return {seat.seat: 0 for seat in swarm.seats[1:]}

    monkeypatch.setattr(cli.guard, "require", lambda environ: "w1:p1")
    monkeypatch.setattr(cli.layout, "HerdrPanes", FakePanes)
    monkeypatch.setattr(cli.launch, "start_all", start_all)
    monkeypatch.setattr(cli.launch, "exited", lambda seats, bare: [])
    monkeypatch.setattr(cli.safety_nudge, "install", lambda environ: launched.append("cron") or "line")
    monkeypatch.setattr(cli.tick, "LiveHerdr", lambda environ: IdleHerdr())
    monkeypatch.setattr(cli.paths.herdr_host, "repo_label", lambda directory: "repo")
    return {
        "HOME": str(tmp_path),
        "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks"),
        "CLAUDE_CODE_SESSION_ID": "d039e169-c93c-4613-a495-d6dfb5284ff5",
        "HERDR_PANE_ID": "w1:p1",
    }


@pytest.mark.feature("quick-swarm")
def test_up_seats_the_caller_as_master_and_launches_the_engineers(quick_env, launched, tmp_path, capsys):
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
    assert launched == ["cron", "eng-1", "eng-2", "eng-3"]
    folder = tmp_path / "scratchpad" / "repo" / "quick-d039e169"
    swarm = registry.load(folder)
    assert swarm is not None and swarm.quick_id == "quick-d039e169" and swarm.directory == str(tmp_path)
    assert [(s.position, s.seat, s.pane_id) for s in swarm.seats] == [
        (1, "master", "w1:p1"),
        (2, "eng-1", "w1:p2"),
        (3, "eng-2", "w1:p3"),
        (4, "eng-3", "w1:p4"),
    ]
    assert swarm.seats[0].session_id == quick_env["CLAUDE_CODE_SESSION_ID"]
    assert [s.name for s in swarm.seats] == [f"quick-d039e169-{s}" for s in ("master", "eng-1", "eng-2", "eng-3")]
    assert paths.folders(quick_env) == [folder]
    assert paths.plan(folder, "eng-3").is_file()
    assert "quick-d039e169" in capsys.readouterr().out


def test_up_gives_each_engineer_its_harness(quick_env, tmp_path):
    assert cli.main(["up", "--agents", "3", "--harness", "codex,claude", "--dir", str(tmp_path)], quick_env) == 0
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None and [s.harness for s in swarm.seats] == ["claude", "codex", "claude"]


def test_up_refuses_a_harness_list_that_does_not_match_the_engineers(quick_env, tmp_path, capsys):
    assert cli.main(["up", "--agents", "3", "--harness", "codex,claude,claude", "--dir", str(tmp_path)], quick_env) == 2
    assert "2 engineers" in capsys.readouterr().err


@pytest.mark.feature("quick-swarm")
def test_an_invalid_harness_count_never_creates_panes(
    quick_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse_layout(*args: object, **kwargs: object) -> None:
        pytest.fail("invalid request created a layout")

    monkeypatch.setattr(cli.layout, "build", refuse_layout)
    assert cli.main(["up", "--agents", "3", "--harness", "codex,claude,claude", "--dir", str(tmp_path)], quick_env) == 2
    assert not (tmp_path / "scratchpad" / "repo" / "quick-d039e169" / registry.FILE).exists()


@pytest.mark.feature("quick-native-authentication")
def test_up_persists_default_for_mixed_engineers_without_changing_master(
    quick_env: dict[str, str], tmp_path: Path
) -> None:
    assert (
        cli.main(
            ["up", "--agents", "3", "--harness", "claude,codex", "--auth", "default", "--dir", str(tmp_path)], quick_env
        )
        == 0
    )
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None
    assert [(row["harness"], row["auth"], row["account"]) for row in map(cli.dataclasses.asdict, swarm.seats)] == [
        ("claude", "routed", ""),
        ("claude", "default", ""),
        ("codex", "default", ""),
    ]


@pytest.mark.feature("quick-native-authentication")
def test_up_explicit_api_auth_marks_every_engineer_and_leaves_the_masters_own_auth_alone(
    quick_env: dict[str, str], tmp_path: Path
) -> None:
    assert cli.main(["up", "--agents", "2", "--auth", "api", "--dir", str(tmp_path)], quick_env) == 0
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None
    assert [(row["harness"], row["auth"], row["account"]) for row in map(cli.dataclasses.asdict, swarm.seats)] == [
        ("claude", "routed", ""),
        ("claude", "api", ""),
    ]


@pytest.mark.feature("quick-native-authentication")
def test_up_with_no_auth_picks_api_by_itself_for_a_master_on_an_inherited_api_token(
    quick_env: dict[str, str], tmp_path: Path
) -> None:
    environ = {
        **quick_env,
        "ANTHROPIC_BASE_URL": "https://gateway.example/v1",
        "ANTHROPIC_AUTH_TOKEN": "unused",
    }
    assert cli.main(["up", "--agents", "2", "--dir", str(tmp_path)], environ) == 0
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None
    assert [(row["harness"], row["auth"], row["account"]) for row in map(cli.dataclasses.asdict, swarm.seats)] == [
        ("claude", "api", ""),
        ("claude", "api", ""),
    ]


@pytest.mark.feature("quick-native-authentication")
def test_up_with_no_auth_still_routes_when_the_master_itself_is_routed_and_accounts_are_registered(
    quick_env: dict[str, str], tmp_path: Path
) -> None:
    environ = {**quick_env, "AH_CC_TOKEN_alpha": "unused"}
    assert cli.main(["up", "--agents", "2", "--dir", str(tmp_path)], environ) == 0
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None
    assert [(row["harness"], row["auth"], row["account"]) for row in map(cli.dataclasses.asdict, swarm.seats)] == [
        ("claude", "routed", ""),
        ("claude", "routed", ""),
    ]


@pytest.mark.feature("quick-native-authentication")
def test_up_with_no_auth_still_picks_api_when_accounts_are_registered_but_the_master_runs_on_a_token(
    quick_env: dict[str, str], tmp_path: Path
) -> None:
    """How the master runs decides: a registered account, stale or fresh, is no fallback for a token master."""
    environ = {
        **quick_env,
        "ANTHROPIC_BASE_URL": "https://gateway.example/v1",
        "ANTHROPIC_AUTH_TOKEN": "unused",
        "AH_CC_TOKEN_stale": "unused",
        "AH_CC_TOKEN_fresh": "unused",
    }
    assert cli.main(["up", "--agents", "2", "--dir", str(tmp_path)], environ) == 0
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None
    assert [(row["harness"], row["auth"], row["account"]) for row in map(cli.dataclasses.asdict, swarm.seats)] == [
        ("claude", "api", ""),
        ("claude", "api", ""),
    ]


@pytest.mark.feature("quick-native-authentication")
def test_up_reports_an_unbound_native_engineer_as_pending(
    quick_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unbound(folder: Path, swarm: registry.Swarm, environ: dict[str, str]) -> dict[str, int]:
        registry.set_state(folder, "eng-1", registry.PENDING)
        return {"eng-1": 0}

    monkeypatch.setattr(cli.launch, "start_all", unbound)
    assert cli.main(["up", "--agents", "2", "--auth", "default", "--dir", str(tmp_path)], quick_env) == 1
    captured = capsys.readouterr()
    rows = [json.loads(line) for line in captured.out.splitlines()]
    assert rows[0]["started"] == {"eng-1": 0}
    assert rows[1]["seat"] == "master"
    assert (rows[2]["seat"], rows[2]["state"], rows[2]["auth"]) == ("eng-1", registry.PENDING, "default")
    assert "eng-1 did not start; the next round retries it" in captured.err


@pytest.mark.feature("quick-native-authentication")
@pytest.mark.parametrize("stage", ["before-state-read", "after-state-write"])
def test_up_refuses_a_registry_removed_during_native_startup(
    stage: str,
    quick_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def interrupted(folder: Path, swarm: registry.Swarm, environ: dict[str, str]) -> dict[str, int]:
        if stage == "before-state-read":
            registry.path(folder).unlink()
        return {"eng-1": 3}

    def remove(folder: Path, name: str, state: str) -> None:
        registry.path(folder).unlink()

    monkeypatch.setattr(cli.launch, "start_all", interrupted)
    if stage == "after-state-write":
        monkeypatch.setattr(cli.registry, "set_state", remove)
    assert cli.main(["up", "--agents", "2", "--auth", "default", "--dir", str(tmp_path)], quick_env) == 2
    captured = capsys.readouterr()
    assert "agentihooks quick: quick swarm registry disappeared during startup" in captured.err.splitlines()
    assert '"state": "ready"' not in captured.out


@pytest.mark.feature("quick-native-authentication")
@pytest.mark.parametrize(
    "choice", ["named:missing", "default,named:missing", "default,routed,default", "named:", "interactive"]
)
def test_invalid_authentication_never_creates_panes(
    choice: str, quick_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse_layout(*args: object, **kwargs: object) -> None:
        pytest.fail("invalid authentication created a layout")

    monkeypatch.setattr(cli.layout, "build", refuse_layout)
    assert (
        cli.main(
            ["up", "--agents", "3", "--harness", "claude,codex", "--auth", choice, "--dir", str(tmp_path)], quick_env
        )
        == 2
    )
    assert not (tmp_path / "scratchpad" / "repo" / "quick-d039e169" / registry.FILE).exists()


@pytest.mark.feature("quick-native-authentication")
def test_up_resolves_named_native_references_per_engineer(quick_env: dict[str, str], tmp_path: Path) -> None:
    environ = {**quick_env, "AH_CC_TOKEN_alpha": "unused", "AH_CX_TOKEN_beta": "unused"}
    assert (
        cli.main(
            [
                "up",
                "--agents",
                "3",
                "--harness",
                "claude,codex",
                "--auth",
                "named:AH_CC_TOKEN_alpha,named:AH_CX_TOKEN_beta",
                "--dir",
                str(tmp_path),
            ],
            environ,
        )
        == 0
    )
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None
    assert [(row["auth"], row["account"]) for row in map(cli.dataclasses.asdict, swarm.seats)] == [
        ("routed", ""),
        ("named", "alpha"),
        ("named", "beta"),
    ]
    assert "unused" not in registry.path(tmp_path / "scratchpad" / "repo" / "quick-d039e169").read_text()


@pytest.mark.feature("quick-swarm")
def test_up_outside_herdr_fails_loudly(monkeypatch, quick_env, tmp_path, capsys):
    def refuse(environ):
        raise guard.QuickError(guard.NOT_INSTALLED)

    monkeypatch.setattr(cli.guard, "require", refuse)
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 2
    assert guard.NOT_INSTALLED in capsys.readouterr().err


@pytest.mark.feature("quick-swarm")
def test_an_engineer_that_fails_to_start_fails_up_and_waits_for_a_relaunch(monkeypatch, quick_env, tmp_path, capsys):
    monkeypatch.setattr(cli.launch, "start_all", lambda folder, swarm, environ: {"eng-1": 0, "eng-2": 3, "eng-3": 0})
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 1
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None and [s.state for s in swarm.seats] == ["ready", "ready", "handoff", "ready"]
    assert "eng-2 did not start" in capsys.readouterr().err


@pytest.mark.feature("quick-swarm")
def test_an_engineer_whose_agent_exits_at_launch_fails_up_and_waits_for_a_relaunch(
    monkeypatch: pytest.MonkeyPatch, quick_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    watched: list[str] = []

    def exited(seats: list[registry.Seat], bare: Callable[[str], bool]) -> list[str]:
        watched.extend(seat.seat for seat in seats if not bare(seat.pane_id))
        return ["eng-3"]

    monkeypatch.setattr(cli.launch, "exited", exited)
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 1
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None and [s.state for s in swarm.seats] == ["ready", "ready", "ready", "handoff"]
    assert watched == ["eng-1", "eng-2", "eng-3"]
    assert "eng-3 did not start" in capsys.readouterr().err


@pytest.mark.feature("quick-up-without-the-hourly-round")
@pytest.mark.parametrize(
    "error", [RuntimeError("the cron table refused the entry"), FileNotFoundError(2, "No such file", "crontab")]
)
def test_up_without_a_cron_table_names_the_reason_and_starts_the_swarm(
    monkeypatch: pytest.MonkeyPatch,
    quick_env: dict[str, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    def refuse(environ: dict[str, str]) -> str:
        raise error

    monkeypatch.setattr(cli.safety_nudge, "install", refuse)
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
    assert f"the hourly round could not be installed ({error}); the swarm starts without it" in capsys.readouterr().err
    assert registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169") is not None


def test_up_twice_is_refused(quick_env, tmp_path, capsys):
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 2
    assert "already up" in capsys.readouterr().err


@pytest.mark.feature("quick-pane-lookup-prefers-the-newest-swarm")
def test_a_new_quick_swarm_in_a_stale_swarms_master_pane_owns_the_pane_and_its_handoff(
    quick_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.recovery, "refusal", lambda found, base, bare: "")
    stale = {**quick_env, "CLAUDE_CODE_SESSION_ID": "6837ebe9-0000-4000-8000-000000000000"}
    assert cli.main(["up", "--dir", str(tmp_path)], stale) == 0
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
    stale_folder = tmp_path / "scratchpad" / "repo" / "quick-6837ebe9"
    folder = tmp_path / "scratchpad" / "repo" / "quick-d039e169"
    assert paths.folders(quick_env) == [stale_folder, folder]
    found = member.find(quick_env)
    assert found is not None and found.folder == folder and found.seat.seat == "master"
    document = tmp_path / "handoff.md"
    document.write_text(
        "# Handoff v2\n## Intent\nRun the quick swarm.\n## Done\n- Started the swarm, commit abc1234 pushed.\n"
        "## Stopped at\nWaiting on eng-1.\n## Decisions and promises\nNone\n"
        "## Next\nRead the room; done when eng-1 reports.\n## Read first\n- seat:eng-1 what this seat holds\n"
        "<!-- handoff complete -->\n"
    )
    assert cli.main(["handoff", str(document)], quick_env) == 0
    pending = handoff_close.quick_pending(quick_env)
    assert pending is not None and pending.folder == folder and pending.seat.seat == "master"
    stale_swarm = registry.load(stale_folder)
    assert stale_swarm is not None and stale_swarm.seats[0].state == registry.READY


def test_send_posts_to_the_room_and_room_reads_it(quick_env, tmp_path, capsys):
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
    folder = tmp_path / "scratchpad" / "repo" / "quick-d039e169"
    engineer = {**quick_env, member.DIR_ENV: str(folder), member.SEAT_ENV: "eng-2", "HERDR_PANE_ID": "w1:p2"}
    IdleHerdr.prompts = []
    assert cli.main(["send", "master", "plan ready"], engineer) == 0
    assert "posted to master: room" in capsys.readouterr().out
    assert IdleHerdr.prompts == [("w1:p1", tick.ROOM.format(count=1))]
    assert cli.main(["room"], quick_env) == 0
    assert "eng-2 -> master: plan ready" in capsys.readouterr().out
    assert room.waiting(folder, "master") == 0


def test_send_to_an_unknown_seat_is_refused(quick_env, tmp_path, capsys):
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
    assert cli.main(["send", "eng-9", "hello"], quick_env) == 2
    assert "eng-9" in capsys.readouterr().err


def test_commands_outside_a_quick_swarm_are_refused(tmp_path, capsys):
    environ = {"HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path / "h")}
    for argv in (["send", "master", "x"], ["room"], ["handoff"], ["status"]):
        assert cli.main(argv, environ) == 2
    assert "not a member of a quick swarm" in capsys.readouterr().err


@pytest.mark.feature("quick-swarm")
def test_stop_forgets_the_swarm_and_its_room_but_keeps_the_seat_folders(quick_env, tmp_path):
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
    folder = tmp_path / "scratchpad" / "repo" / "quick-d039e169"
    room.post(folder, "eng-1", "master", "bye", 1)
    assert cli.main(["stop"], quick_env) == 0
    assert registry.load(folder) is None and paths.folders(quick_env) == []
    assert not paths.room(folder).exists() and paths.plan(folder, "eng-1").is_file()


@pytest.mark.feature("quick-room-notice-after-read")
def test_a_swarm_started_again_in_its_folder_tells_and_reads_its_first_new_line(
    quick_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "scratchpad" / "repo" / "quick-d039e169"
    engineer = {**quick_env, member.DIR_ENV: str(folder), member.SEAT_ENV: "eng-2", "HERDR_PANE_ID": "w1:p2"}
    for text in ("old plan", "new plan"):
        assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
        capsys.readouterr()
        assert cli.main(["send", "master", text], engineer) == 0
        assert capsys.readouterr().out == "posted to master: room\n"
        assert cli.main(["room"], quick_env) == 0
        assert capsys.readouterr().out == f"eng-2 -> master: {text}\n"
        assert cli.main(["stop"], quick_env) == 0
    assert paths.plan(folder, "eng-2").is_file()


def test_status_lists_every_seat(quick_env, tmp_path, capsys):
    assert cli.main(["up", "--dir", str(tmp_path)], quick_env) == 0
    capsys.readouterr()
    assert cli.main(["status"], quick_env) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["seat"] for row in rows] == ["master", "eng-1", "eng-2", "eng-3"]


@pytest.mark.feature("quick-swarm")
def test_status_rows_carry_every_seat_field(
    quick_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["up", "--agents", "2", "--dir", str(tmp_path)], quick_env) == 0
    capsys.readouterr()
    assert cli.main(["status"], quick_env) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    expected = {"position", "seat", "pane_id", "harness", "name", "session_id", "state", "auth", "account"}
    assert all(expected <= set(row) for row in rows)


@pytest.mark.feature("quick-swarm")
@pytest.mark.parametrize(
    ("bare", "tracked", "taken"), [(False, "idle", True), (True, "idle", True), (True, "unknown", False)]
)
def test_status_names_the_adopt_command_of_a_pending_seat_whose_pane_holds_an_agent(
    quick_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bare: bool,
    tracked: str,
    taken: bool,
) -> None:
    environ = {**quick_env, "HOME": str(tmp_path / "my home")}
    assert cli.main(["up", "--agents", "3", "--dir", str(tmp_path)], environ) == 0
    folder = tmp_path / "my home" / "scratchpad" / "repo" / "quick-d039e169"
    assert registry.set_state(folder, "eng-1", registry.PENDING) is not None
    monkeypatch.setattr(IdleHerdr, "bare", lambda self, pane_id: bare)
    monkeypatch.setattr(IdleHerdr, "status", lambda self, pane_id: tracked)
    capsys.readouterr()
    assert cli.main(["status"], environ) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    adopt = f"agentihooks quick relaunch eng-1 --folder '{folder}' --adopt"
    assert {row["seat"]: row["occupied"] for row in rows if "occupied" in row} == ({"eng-1": adopt} if taken else {})


@pytest.mark.feature("quick-local-command")
@pytest.mark.parametrize(
    "options",
    [
        ["--harness", "program"],
        ["--command", "not json"],
        ["--command", '["/nowhere/tool"]'],
        ["--engineer-command", '4=["/usr/bin/env"]'],
    ],
)
def test_an_invalid_command_never_creates_panes(
    quick_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    def refuse_layout(*args: object, **kwargs: object) -> None:
        pytest.fail("invalid command created a layout")

    monkeypatch.setattr(cli.layout, "build", refuse_layout)
    assert cli.main(["up", "--agents", "3", *options, "--dir", str(tmp_path)], quick_env) == 2
    assert not (tmp_path / "scratchpad" / "repo" / "quick-d039e169" / registry.FILE).exists()


@pytest.mark.feature("quick-local-command")
def test_up_saves_each_engineers_command_and_status_shows_only_its_safe_identity(
    quick_env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    options = ["--harness", "claude,program", "--engineer-command", '2=["/usr/bin/env", "--private-flag"]']
    assert cli.main(["up", "--agents", "3", *options, "--dir", str(tmp_path)], quick_env) == 0
    swarm = registry.load(tmp_path / "scratchpad" / "repo" / "quick-d039e169")
    assert swarm is not None
    assert [seat.command for seat in swarm.seats] == [(), (), ("/usr/bin/env", "--private-flag")]
    initial = capsys.readouterr().out
    assert "--private-flag" not in initial
    assert cli.main(["status"], quick_env) == 0
    out = capsys.readouterr().out
    rows = [json.loads(line) for line in out.splitlines()]
    assert "--private-flag" not in out and all("command" not in row for row in rows)
    assert rows[2]["identity"] == {"kind": "program", "program": "env", "arguments": 1}
    assert rows[2]["capabilities"] == {"agent_hooks": False, "automatic_handoff": False, "prompt_typing": False}
    assert rows[1]["identity"] == {"kind": "native", "program": "claude", "arguments": 0}


@pytest.mark.feature("quick-local-command")
def test_up_resolves_the_command_from_its_selected_directory(quick_env: dict[str, str], tmp_path: Path) -> None:
    selected = tmp_path / "selected directory"
    selected.mkdir()
    tool = selected / "wrapper"
    tool.write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    tool.chmod(0o700)
    environ = {**quick_env, "PWD": str(tmp_path / "other")}
    assert (
        cli.main(
            ["up", "--agents", "2", "--harness", "program", "--command", '["./wrapper"]', "--dir", str(selected)],
            environ,
        )
        == 0
    )
    folder = cli.paths.folder_for(environ, cli.paths.quick_id(environ), selected)
    swarm = registry.load(folder)
    assert swarm is not None
    assert swarm.seats[1].command == (str(tool),)


@pytest.mark.feature("quick-local-command")
def test_up_refuses_a_missing_directory_before_layout(
    quick_env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        pytest.fail("missing directory changed layout")

    monkeypatch.setattr(cli.layout, "build", refuse)
    assert cli.main(["up", "--dir", str(tmp_path / "missing")], quick_env) == 2
    assert capsys.readouterr().err.splitlines() == [
        "agentihooks quick: the requested engineer directory is unavailable"
    ]


@pytest.mark.feature("quick-native-authentication")
@pytest.mark.parametrize(
    ("selection", "mode", "account", "automatic"),
    [
        ("routed", "routed", "", True),
        ("default", "default", "", False),
        ("named:alpha", "named", "alpha", False),
    ],
)
def test_status_exposes_saved_authentication_and_tier_metadata(
    selection: str,
    mode: str,
    account: str,
    automatic: bool,
    quick_env: dict[str, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ = {**quick_env, "AH_CC_TOKEN_alpha": "unused"}
    assert cli.main(["up", "--agents", "2", "--auth", selection, "--dir", str(tmp_path)], environ) == 0
    capsys.readouterr()
    assert cli.main(["status"], environ) == 0
    output = capsys.readouterr().out
    rows = [json.loads(line) for line in output.splitlines()]
    assert (rows[1]["harness"], rows[1]["auth"], rows[1]["account"], rows[1]["automatic_tiers"]) == (
        "claude",
        mode,
        account,
        automatic,
    )
    assert "automatic_tiers" not in rows[0]
    assert "unused" not in output


@pytest.mark.feature("quick-native-authentication")
def test_master_context_exposes_each_safe_authentication_selection(tmp_path: Path) -> None:
    master = registry.Seat(1, "master", "w1:p1", "claude", "quick-proof-master")
    swarm = registry.Swarm(
        "quick-proof",
        str(tmp_path),
        (
            master,
            registry.Seat(2, "eng-1", "w1:p2", "claude", "quick-proof-eng-1", auth="default"),
            registry.Seat(3, "eng-2", "w1:p3", "codex", "quick-proof-eng-2", auth="named", account="alpha"),
            registry.Seat(4, "eng-3", "w1:p4", "claude", "quick-proof-eng-3"),
        ),
    )
    lines = seeds.opening(member.Member(tmp_path, swarm, master)).splitlines()
    for name, position, harness, choice, tiers in (
        ("eng-1", 2, "claude", "default", "outside automatic tiers"),
        ("eng-2", 3, "codex", "named:alpha", "outside automatic tiers"),
        ("eng-3", 4, "claude", "routed", "automatic tiers"),
    ):
        assert (
            f"- {name} in pane {position} ({harness}, session quick-proof-{name}); "
            f"seat folder {paths.seat_dir(tmp_path, name)}; authentication {choice}, {tiers}"
        ) in lines


def test_herdr_columns_read_the_tab_layout(monkeypatch):
    layout = {"layout": {"panes": [{"pane_id": "w1:p1", "rect": {"x": 0, "width": 80}}]}}
    monkeypatch.setattr(herdr_host, "_cli", lambda args, environ: layout)
    assert herdr_host.columns("w1:p1", {}) == {"w1:p1": (0, 80)}


def test_herdr_split_right_returns_the_new_pane(monkeypatch, tmp_path):
    seen: list[list[str]] = []
    pane = {"pane": {"workspace_id": "w1", "tab_id": "t1", "pane_id": "w1:p2", "terminal_id": "term"}}
    monkeypatch.setattr(herdr_host, "_cli", lambda args, environ: seen.append(args) or pane)
    assert herdr_host.split_right("w1:p1", tmp_path, {}, 0.25).pane_id == "w1:p2"
    assert seen == [
        ["pane", "split", "w1:p1", "--direction", "right", "--ratio", "0.25", "--cwd", str(tmp_path), "--no-focus"]
    ]


def test_herdr_existing_pane_and_run_with_variables(monkeypatch, tmp_path):
    seen: list[list[str]] = []
    pane = {"pane": {"workspace_id": "w1", "tab_id": "t1", "pane_id": "w1:p2"}}
    monkeypatch.setattr(herdr_host, "_cli", lambda args, environ: seen.append(args) or pane)
    assert herdr_host.existing_pane("w1:p2", {}).tab_id == "t1"
    herdr_host.run("w1:p2", tmp_path / "l.sh", {}, {"HERDR_AGENT": "codex"})
    assert seen[-1] == ["pane", "run", "w1:p2", f"HERDR_AGENT=codex exec {tmp_path / 'l.sh'}"]
    herdr_host.run("w1:p2", tmp_path / "l.sh", {})
    assert seen[-1] == ["pane", "run", "w1:p2", f"exec {tmp_path / 'l.sh'}"]


def test_herdr_bare_shell_reads_the_pane_processes(monkeypatch):
    monkeypatch.setattr(herdr_host, "_cli", lambda args, environ: {"foreground_processes": [{"name": "bash"}]})
    assert isinstance(herdr_host.process_info("w1:p2", {}), dict)
