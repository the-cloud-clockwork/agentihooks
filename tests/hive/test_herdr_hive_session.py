from __future__ import annotations

import importlib
import json
import signal
import subprocess
import threading
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import machine
from scripts.hive.auth import HiveError
from scripts.swarm_v2.herdr import hive_session

pytestmark = pytest.mark.unit
HIVE = "hive-8k2g"


class Herdr:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.workspaces: list[dict[str, Any]] = []
        self.panes: dict[str, dict[str, Any]] = {}
        self.next_id = 0

    def pane(self) -> dict[str, Any]:
        self.next_id += 1
        pane = {
            "pane_id": f"w1:p{self.next_id}",
            "terminal_id": f"viewer-{self.next_id}",
            "workspace_id": "w1",
            "tab_id": f"w1:t{self.next_id}",
            "tokens": {},
        }
        self.panes[pane["pane_id"]] = pane
        return pane

    def __call__(self, args: list[str]) -> dict[str, Any]:
        self.commands.append(args)
        if args[:2] == ["workspace", "list"]:
            return {"workspaces": self.workspaces}
        if args[:2] == ["workspace", "create"]:
            workspace = {"workspace_id": "w1", "label": args[args.index("--label") + 1]}
            self.workspaces.append(workspace)
            return {"workspace": workspace, "root_pane": self.pane()}
        if args[:2] == ["pane", "list"]:
            return {"panes": list(self.panes.values())}
        if args[:2] == ["tab", "create"]:
            return {"root_pane": self.pane()}
        if args[:2] == ["pane", "close"]:
            del self.panes[args[2]]
        elif args[:2] == ["pane", "report-metadata"]:
            for i, arg in enumerate(args):
                if arg == "--token":
                    key, value = args[i + 1].split("=", 1)
                    self.panes[args[2]]["tokens"][key] = value
        return {}


def module() -> Any:
    return importlib.import_module("scripts.swarm_v2.herdr.hive_view")


def agent(name: str, member: str, **changes: Any) -> Any:
    return module().Agent(
        key=name,
        name=name,
        member=member,
        target=f"ssh://worker@{member}:2222",
        terminal="term_same_on_both_pods",
        kind="codex",
        state="working",
        **changes,
    )


def reports(herdr: Herdr) -> list[list[str]]:
    return [command for command in herdr.commands if command[:2] == ["pane", "report-agent"]]


@pytest.mark.feature("herdr-follows-hive-pods")
def test_both_pods_share_one_hive_group_and_ended_agents_lose_only_their_viewers() -> None:
    herdr = Herdr()
    projection = module().Projection(HIVE, herdr)
    first, second = agent("first", "pod-a"), agent("second", "pod-b")
    projection.sync([first, second])
    assert [workspace["label"] for workspace in herdr.workspaces] == [HIVE]
    assert len(herdr.panes) == 2
    before = {pane["tokens"]["hive_agent"]: pane["pane_id"] for pane in herdr.panes.values()}
    projection.sync([second])
    assert list(herdr.panes) == [before["second"]]
    assert ["pane", "close", before["first"]] in herdr.commands
    assert not any(command[:1] == ["machine"] for command in herdr.commands)


@pytest.mark.parametrize("kind", ["codex", "claude"])
@pytest.mark.parametrize("state", ["working", "waiting", "idle"])
@pytest.mark.feature("herdr-follows-hive-pods")
def test_reports_actual_agent_kind_and_state_instead_of_outer_shell_detection(kind: str, state: str) -> None:
    herdr = Herdr()
    projection = module().Projection(HIVE, herdr)
    active = replace(agent("first", "pod-a"), kind=kind, state=state)
    projection.sync([active])
    report = reports(herdr)[-1]
    assert report[report.index("--agent") + 1] == kind
    assert report[report.index("--state") + 1] == ("blocked" if state == "waiting" else state)
    if state == "waiting":
        assert any("blocked=waiting" in command for command in herdr.commands)
    projection.sync([replace(active, state="working")])
    assert reports(herdr)[-1][reports(herdr)[-1].index("--state") + 1] == "working"


@pytest.mark.feature("herdr-follows-hive-pods")
def test_pod_address_change_replaces_only_its_viewer_and_keeps_the_hive_session() -> None:
    herdr = Herdr()
    projection = module().Projection(HIVE, herdr)
    first, sibling = agent("first", "pod-a"), agent("sibling", "pod-b")
    projection.sync([first, sibling])
    before = {pane["tokens"]["hive_agent"]: pane["pane_id"] for pane in herdr.panes.values()}
    projection.sync([replace(first, target="ssh://worker@new-pod-a:2222"), sibling])
    assert before["sibling"] in herdr.panes
    assert before["first"] not in herdr.panes
    assert len(herdr.workspaces) == 1
    assert any("new-pod-a" in " ".join(command) for command in herdr.commands if command[:2] == ["pane", "run"])
    assert not any("stop" in command or "kill" in command for command in herdr.commands)


@pytest.mark.feature("herdr-follows-hive-pods")
def test_restart_reuses_live_views_and_server_loss_rebuilds_without_stopping_source_agents() -> None:
    herdr = Herdr()
    active = [agent("first", "pod-a"), agent("second", "pod-b")]
    module().Projection(HIVE, herdr).sync(active)
    before = set(herdr.panes)
    runs = len([command for command in herdr.commands if command[:2] == ["pane", "run"]])
    module().Projection(HIVE, herdr).sync(active)
    assert set(herdr.panes) == before
    assert len([command for command in herdr.commands if command[:2] == ["pane", "run"]]) == runs
    herdr.panes.clear()
    herdr.workspaces.clear()
    module().Projection(HIVE, herdr).sync(active)
    assert len(herdr.panes) == 2
    assert not any(command[:1] in (["machine"], ["server"], ["agent"]) for command in herdr.commands)
    assert not any("kill" in " ".join(command) or "server stop" in " ".join(command) for command in herdr.commands)


@pytest.mark.parametrize("suffix", ["0", "1", "17"])
@pytest.mark.feature("herdr-follows-hive-pods")
def test_numeric_suffixes_behind_hive_codes_are_refused_before_any_entry_write(suffix: str) -> None:
    machine.check_entry_label(HIVE)
    with pytest.raises(HiveError, match="hive code"):
        machine.check_entry_label(f"{HIVE}-{suffix}")


@pytest.mark.feature("herdr-follows-hive-pods")
def test_unavailable_pod_retains_its_viewer_but_an_explicitly_ended_agent_does_not() -> None:
    herdr = Herdr()
    first, second = agent("first", "pod-a"), agent("second", "pod-b")
    projection = module().Projection(HIVE, herdr)
    projection.sync([first, second])
    before = {pane["tokens"]["hive_agent"]: pane["pane_id"] for pane in herdr.panes.values()}
    projection.sync([], held={"first"})
    assert set(herdr.panes) == {before["first"]}
    assert before["second"] not in herdr.panes


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize("retained_kind", [None, "codex"])
def test_cold_restart_reuses_restored_layout_without_accumulating_empty_screens(retained_kind: str | None) -> None:
    herdr = Herdr()
    active = [agent("first", "pod-a"), agent("second", "pod-b")]
    module().Projection(HIVE, herdr).sync(active)
    for _ in range(3):
        for pane in herdr.panes.values():
            pane["tokens"] = {}
            pane["agent"] = retained_kind
        herdr.pane()
        module().Projection(HIVE, herdr).sync(active)
        assert len(herdr.panes) == 2
        assert {pane["tokens"]["hive_agent"] for pane in herdr.panes.values()} == {"first", "second"}
        assert len(herdr.workspaces) == 1


SILENT = (["pane", "run"], ["pane", "report-agent"], ["pane", "report-metadata"])


def program(herdr: Herdr) -> Callable[..., subprocess.CompletedProcess[str]]:
    def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        args = command[command.index("--session") + 2 :]
        if "--clear-state-labels" in args and "--state-label" in args:
            return subprocess.CompletedProcess(command, 2, "", "cannot set and clear the same metadata field")
        result = herdr(args)
        reply = "" if args[:2] in SILENT else json.dumps({"id": "cli", "result": result})
        return subprocess.CompletedProcess(command, 0, reply, "")

    return run


@pytest.mark.feature("herdr-follows-hive-pods")
def test_a_herdr_that_prints_nothing_gets_each_viewer_line_once(monkeypatch: pytest.MonkeyPatch) -> None:
    herdr = Herdr()
    monkeypatch.setattr(subprocess, "run", program(herdr))
    projection = module().Projection(HIVE, hive_session.Runtime("fixture", {}).cli)
    active = [agent("first", "pod-a"), replace(agent("second", "pod-b"), state="waiting")]
    projection.sync(active)
    assert {pane["tokens"]["hive_agent"] for pane in herdr.panes.values()} == {"first", "second"}
    projection.sync(active)
    assert len([command for command in herdr.commands if command[:2] == ["pane", "run"]]) == 2
    assert len(herdr.panes) == 2


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.parametrize(
    ("code", "out", "err"),
    [
        (0, "noise /client/key", ""),
        (255, "", "/client/key refused"),
        (1, "", '{"error":{"code":"pane_not_found","message":"/client/key"}}'),
        (0, '{"result":[]}', "/client/key"),
    ],
    ids=["not-json", "no-route", "refused", "no-result"],
)
def test_an_unusable_answer_names_its_command_and_nothing_private(
    monkeypatch: pytest.MonkeyPatch, code: int, out: str, err: str
) -> None:
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], code, out, err)))
    with pytest.raises(HiveError, match="herdr pane run") as failed:
        hive_session.Runtime("fixture", {}).cli(["pane", "run", "w1:p1", "exec ssh -i /client/key"])
    assert "/client/key" not in str(failed.value)


@pytest.mark.feature("herdr-follows-hive-pods")
def test_a_herdr_that_does_not_answer_in_time_names_its_command_and_nothing_private(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("exec ssh -i /client/key", 10)))
    with pytest.raises(HiveError, match="herdr pane run") as failed:
        hive_session.Runtime("fixture", {}).cli(["pane", "run", "w1:p1", "exec ssh -i /client/key"])
    assert "/client/key" not in str(failed.value)


@pytest.mark.feature("herdr-follows-hive-pods")
def test_an_unreadable_server_status_names_its_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, "noise", "")))
    with pytest.raises(HiveError, match="herdr status server"):
        hive_session.Runtime("fixture", {}).ensure()


@pytest.mark.feature("herdr-follows-hive-pods")
def test_an_empty_list_of_herdr_ends_the_pass_with_its_command() -> None:
    with pytest.raises(HiveError, match="herdr workspace list"):
        module().Projection(HIVE, lambda args: {}).sync([agent("first", "pod-a")])


class Ticks:
    def __init__(self, callback: Callable[[], None], **_kwargs: Any) -> None:
        self.callback = callback

    def start(self) -> None:
        for _ in range(3):
            self.callback()

    def close(self) -> None:
        pass


class Passed(threading.Event):
    def wait(self, timeout: float | None = None) -> bool:
        return True


@pytest.fixture
def ticking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hive_session, "Interval", Ticks)
    monkeypatch.setattr(hive_session, "threading", SimpleNamespace(Event=Passed))
    monkeypatch.setattr(signal, "signal", Mock())


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.usefixtures("ticking")
def test_a_failed_pass_prints_the_command_that_failed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HIVE_HERDR_TARGETS", "{}")
    monkeypatch.setattr(hive_session.Runtime, "ensure", lambda self: self.cli(["workspace", "list"]))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 1, "", "/client/key")))
    assert hive_session.main(["--hive", HIVE, "--session", "fixture"]) == 0
    said = capsys.readouterr().err
    assert "herdr workspace list" in said
    assert "/client/key" not in said


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.usefixtures("ticking")
@pytest.mark.parametrize(
    ("code", "terminals", "attached"),
    [(0, ["another"], 1), (0, ["ended"], 3), (255, [], 3)],
    ids=["terminal-gone", "terminal-there", "worker-away"],
)
def test_a_viewer_ends_only_when_its_worker_no_longer_lists_the_terminal(
    monkeypatch: pytest.MonkeyPatch, code: int, terminals: list[str], attached: int
) -> None:
    listing = json.dumps({"result": {"panes": [{"terminal_id": terminal} for terminal in terminals]}})
    answer = subprocess.CompletedProcess([], code, listing if code == 0 else "", "")
    opened = Mock(return_value=Mock(poll=Mock(return_value=1)))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=answer))
    monkeypatch.setattr(subprocess, "Popen", opened)
    assert hive_session.main(["view", "--target", "ssh://worker@pod-a:2222", "--terminal", "ended"]) == 0
    assert opened.call_count == attached


@pytest.mark.feature("herdr-follows-hive-pods")
@pytest.mark.usefixtures("ticking")
def test_a_viewer_stays_when_the_question_to_its_worker_can_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = Mock(return_value=Mock(poll=Mock(return_value=1)))
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=OSError("no process left")))
    monkeypatch.setattr(subprocess, "Popen", opened)
    assert hive_session.main(["view", "--target", "ssh://worker@pod-a:2222", "--terminal", "ended"]) == 0
    assert opened.call_count == 3
