from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import claude_config, deps_preflight, install, tool_deps


@dataclass
class Init:
    manifest: Path
    tool: Path
    marker: Path
    monkeypatch: pytest.MonkeyPatch
    between: dict[str, Callable[[], object]] = field(default_factory=dict)

    def declare(self, **changed: object) -> None:
        entry = {"id": "probe", "kind": "uv-tool", "check": [str(self.tool)], "install": ["touch", str(self.marker)]}
        self.manifest.write_text(json.dumps({"deps": [{**entry, **changed}]}))

    def run(self) -> None:
        self.monkeypatch.setattr(sys, "argv", ["agentihooks", "init", "--profile", "default"])
        install.main()


@pytest.fixture
def init(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Init:
    tool = tmp_path / "tool"
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    found = Init(tmp_path / "deps.json", tool, tmp_path / "installed", monkeypatch)
    found.declare()
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    for key in ("AGENTIHOOKS_PROFILE", "AGENTIHOOKS_SETTINGS_PROFILE", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_SWARM"):
        monkeypatch.setenv(key, "")
    for name in ("_get_bundle_path", "_get_user_bundle_path", "_get_shared_bundle_path"):
        monkeypatch.setattr(install, name, lambda: None)
    monkeypatch.setattr(install, "_rerender_profile_homes", Mock())
    monkeypatch.setattr(install, "_update_bashrc_block", Mock())
    monkeypatch.setattr("scripts.herdr_setup.init_step", Mock())
    monkeypatch.setattr("scripts.swarm_ledger.ledger_ca.install", Mock(return_value=""))
    monkeypatch.setattr(deps_preflight, "refresh_codex_wrapper", Mock())
    monkeypatch.setattr(deps_preflight, "manifest_paths", lambda: [found.manifest])
    monkeypatch.setattr(tool_deps, "missing_here", lambda: [])

    def install_global(args: Any) -> None:
        found.between.get(args.install_target, lambda: None)()
        install._register_target_global(args.profile, args.settings_profile, args.install_target)

    monkeypatch.setattr(install, "install_global", install_global)
    return found


def checks(event: str = "start") -> list[dict[str, Any]]:
    records = [json.loads(line) for line in deps_preflight.checks_log().read_text().splitlines()]
    return [record for record in records if record.get("event") == event]


@pytest.mark.feature("init-checks-dependencies-once")
def test_one_init_checks_once_for_every_harness(init: Init) -> None:
    init.run()

    assert [record["run"] for record in checks()] == ["full"]
    (reused,) = checks("reuse")
    assert (reused["reason"], reused["force"], reused["failed"]) == ("install", True, [])


@pytest.mark.feature("init-checks-dependencies-once")
def test_the_next_init_checks_again(init: Init) -> None:
    init.run()
    init.run()

    assert len(checks()) == 2


@pytest.mark.feature("init-checks-dependencies-once")
def test_a_forced_check_outside_an_init_always_runs(init: Init) -> None:
    init.run()
    deps_preflight.ensure(quiet=True, force=True)
    deps_preflight.ensure(quiet=True, force=True)

    assert len(checks()) == 3


def _tool_changes(init: Init) -> None:
    init.tool.write_text("#!/bin/sh\n# newer\nexit 0\n")


def _manifest_changes(init: Init) -> None:
    init.declare(hint="changed")


def _settings_change(init: Init) -> None:
    path = claude_config.claude_home() / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"enabledPlugins": {"new@market": true}}')


def _mcp_servers_change(init: Init) -> None:
    path = claude_config.claude_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"mcpServers": {"google-docs": {}}}')


@pytest.mark.feature("init-checks-dependencies-once")
@pytest.mark.parametrize("change", [_tool_changes, _manifest_changes, _settings_change, _mcp_servers_change])
def test_an_input_changed_between_the_passes_is_checked_again(init: Init, change: Callable[[Init], None]) -> None:
    init.between["codex"] = lambda: change(init)

    init.run()

    assert len(checks()) == 2


@pytest.mark.feature("init-checks-dependencies-once")
def test_a_session_writing_its_own_state_keeps_the_result(init: Init) -> None:
    path = claude_config.claude_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"mcpServers": {"a": {}}, "numStartups": 1}')
    init.between["codex"] = lambda: path.write_text('{"mcpServers": {"a": {}}, "numStartups": 2}')

    init.run()

    assert len(checks()) == 1


@pytest.mark.feature("init-checks-dependencies-once")
def test_an_unsatisfied_entry_is_checked_again(init: Init) -> None:
    init.declare(kind="system", check=["sh", "-c", "exit 1"], required=False)

    init.run()

    assert [record["failed"] for record in checks("finish")] == [["probe"], ["probe"]]


@pytest.mark.feature("init-checks-dependencies-once")
def test_an_entry_the_first_pass_installed_is_checked_again(init: Init) -> None:
    init.declare(check=["test", "-e", str(init.marker)])

    init.run()

    assert init.marker.exists()
    assert [record["failed"] for record in checks("finish")] == [[], []]


@pytest.mark.feature("init-checks-dependencies-once")
def test_a_declared_python_package_the_first_pass_installed_is_checked_again(init: Init) -> None:
    init.monkeypatch.setattr(tool_deps, "missing_here", Mock(side_effect=[["absent-package"], []]))
    init.monkeypatch.setattr(tool_deps, "install", Mock())

    init.run()

    assert len(checks()) == 2
