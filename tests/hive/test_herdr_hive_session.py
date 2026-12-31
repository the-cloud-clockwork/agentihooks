from __future__ import annotations

import importlib
from dataclasses import replace
from typing import Any

import pytest

from scripts.hive import machine
from scripts.hive.auth import HiveError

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
