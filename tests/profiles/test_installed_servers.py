"""A session on the installed home names that home to the shared server and reads the brain there."""

import json
import tomllib
from pathlib import Path
from typing import Any

import pytest

from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_brain_server_once import DIRECT, Serve
from tests.profiles.test_brain_server_once import brain as brain
from tests.profiles.test_brain_server_once import folder as folder
from tests.profiles.test_brain_server_once import ports as ports
from tests.profiles.test_brain_server_once import serve as serve
from tests.profiles.test_native_install import _install
from tests.profiles.test_native_install import machine as machine
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

CLAUDE, CODEX = "x-agentihooks-claude-config-dir", "x-agentihooks-codex-home"
COPILOT = "x-agentihooks-copilot-home"


@pytest.fixture(autouse=True)
def _log_inside_the_test(serve: Serve, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The servers of the module log beside themselves, where the installer of a test may not write."""
    monkeypatch.setattr("hooks.common.LOG_FILE", str(tmp_path / "hooks.log"))


def _servers(target: str) -> dict[str, Any]:
    if target == "claude":
        return json.loads((Path.home() / ".claude.json").read_text())["mcpServers"]
    if target == "codex":
        return tomllib.loads((Path.home() / ".codex" / "config.toml").read_text())["mcp_servers"]
    return json.loads((Path.home() / ".copilot" / "mcp-config.json").read_text())["mcpServers"]


def _names_the_installed_home(target: str) -> bool:
    shared = _servers(target)["agentihooks"]
    if target == "claude":
        return shared["headers"][CLAUDE] == f"${{CLAUDE_CONFIG_DIR:-{Path.home() / '.claude'}}}"
    if target == "copilot":
        return shared["headers"] == {"x-agentihooks-target": target, COPILOT: str(Path.home() / ".copilot")}
    fixed, own = shared["http_headers"], shared["env_http_headers"]
    return (fixed[CODEX], own[CODEX]) == (str(Path.home() / ".codex"), "CODEX_HOME")


def _put(target: str, name: str, entry: dict[str, Any]) -> None:
    """An entry the user wrote before any install."""
    if target == "codex":
        path = Path.home() / ".codex" / "config.toml"
        path.write_text(f'{path.read_text()}\n[mcp_servers.{name}]\nurl = "{entry["url"]}"\n')
        return
    path = Path.home() / {"claude": ".claude.json", "copilot": ".copilot/mcp-config.json"}[target]
    doc = json.loads(path.read_text()) if path.is_file() else {}
    doc.setdefault("mcpServers", {})[name] = entry
    path.write_text(json.dumps(doc))


@pytest.mark.feature("brain-server-installed-home")
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_an_install_names_its_home_and_leaves_the_direct_brain_out(
    machine: Any, brain: dict[str, Path], serve: Serve, target: str
) -> None:
    serve("off")
    _install(machine, target)
    today = _servers(target)
    assert "agentibrain" in today and _names_the_installed_home(target)

    serve("on")
    _install(machine, target)
    assert set(today) - set(_servers(target)) == {"agentibrain"}
    assert _names_the_installed_home(target)


@pytest.mark.feature("brain-server-installed-home")
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
@pytest.mark.parametrize("mode", ["away", "down"])
def test_the_direct_brain_is_back_at_the_next_install_after_the_proxy_went_away(
    machine: Any, brain: dict[str, Path], serve: Serve, target: str, mode: str
) -> None:
    serve("on")
    _install(machine, target)
    assert "agentibrain" not in _servers(target)

    serve(mode)
    _install(machine, target)
    assert _servers(target)["agentibrain"]["url"] == DIRECT["url"]


@pytest.mark.feature("brain-server-installed-home")
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
def test_a_chain_that_does_not_name_the_brain_keeps_the_direct_one(
    machine: Any, brain: dict[str, Path], serve: Serve, target: str
) -> None:
    manifest = brain["profiles"] / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text().replace("  brain: {}\n", "  brain: false\n"))
    _commit(brain["bundle"], "no brain")
    serve("on")
    _install(machine, target)

    assert _servers(target)["agentibrain"]["url"] == DIRECT["url"]


@pytest.mark.feature("brain-server-installed-home")
def test_an_install_of_another_harness_keeps_the_direct_brain_out_of_claude(
    machine: Any, brain: dict[str, Path], serve: Serve
) -> None:
    serve("on")
    _install(machine, "claude")
    _install(machine, "codex")

    assert "agentibrain" not in _servers("claude") and _names_the_installed_home("claude")


@pytest.mark.feature("brain-server-installed-home")
def test_an_install_that_lost_its_record_knows_its_entry_that_names_the_home(
    machine: Any, brain: dict[str, Path], serve: Serve
) -> None:
    serve("on")
    _install(machine, "claude")
    state = machine._load_state()
    state["managed_mcp_servers"] = []
    machine._save_state(state)
    _install(machine, "claude")

    assert "agentibrain" not in _servers("claude") and _names_the_installed_home("claude")


@pytest.mark.feature("brain-server-installed-home")
def test_copilot_names_its_home_and_keeps_a_filtered_direct_brain(
    machine: Any, brain: dict[str, Path], serve: Serve
) -> None:
    spec = {**DIRECT, "disabled_tools": ["brain_ingest"]}
    (brain["profiles"] / "dc-base" / ".claude" / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"agentibrain": spec}})
    )
    _commit(brain["bundle"], "filter the brain")
    serve("on")
    _install(machine, "copilot")

    assert _servers("copilot")["agentibrain"]["excludeTools"] == ["brain_ingest"]
    assert _names_the_installed_home("copilot")


@pytest.mark.feature("brain-server-installed-home")
@pytest.mark.parametrize("name", ["agentibrain", "agentihooks"])
def test_an_entry_of_the_users_own_stays_as_it_is(
    machine: Any, brain: dict[str, Path], serve: Serve, name: str
) -> None:
    mine = {"type": "http", "url": "https://mine.example.test/mcp"}
    _put("claude", name, mine)
    serve("on")
    _install(machine, "claude")

    servers = _servers("claude")
    assert servers[name] == mine
    assert servers["agentibrain"]["url"] in (mine["url"], DIRECT["url"])


@pytest.mark.feature("brain-server-installed-home")
def test_a_brain_the_user_adds_after_ours_left_is_theirs(machine: Any, brain: dict[str, Path], serve: Serve) -> None:
    serve("on")
    _install(machine, "claude")
    mine = {"type": "http", "url": "https://mine.example.test/mcp"}
    _put("claude", "agentibrain", mine)
    _install(machine, "claude")

    assert _servers("claude")["agentibrain"] == mine


@pytest.mark.feature("brain-server-installed-home")
def test_a_brain_the_user_adds_to_copilot_after_ours_left_and_no_profile_ships_one_is_theirs(
    machine: Any, brain: dict[str, Path], serve: Serve
) -> None:
    serve("on")
    _install(machine, "copilot")
    assert "agentibrain" not in _servers("copilot")
    (brain["profiles"] / "dc-base" / ".claude" / ".mcp.json").unlink()
    _commit(brain["bundle"], "ship no brain server")
    mine = {"type": "http", "url": "https://mine.example.test/mcp"}
    _put("copilot", "agentibrain", mine)
    _install(machine, "copilot")

    assert _servers("copilot")["agentibrain"] == mine


@pytest.mark.feature("brain-server-installed-home")
@pytest.mark.parametrize("later", ["on", "down"])
def test_a_brain_the_user_adds_to_codex_after_ours_left_and_no_profile_ships_one_is_theirs(
    machine: Any, brain: dict[str, Path], serve: Serve, later: str
) -> None:
    serve("on")
    _install(machine, "codex")
    assert "agentibrain" not in _servers("codex")
    (brain["profiles"] / "dc-base" / ".claude" / ".mcp.json").unlink()
    _commit(brain["bundle"], "ship no brain server")
    mine = {"url": "https://mine.example.test/mcp"}
    _put("codex", "agentibrain", mine)
    serve(later)
    _install(machine, "codex")

    assert _servers("codex").get("agentibrain") == mine


@pytest.mark.feature("brain-server-installed-home")
@pytest.mark.parametrize(("url", "ours"), [("http://127.0.0.1:8104/mcp", True), ("http://127.0.0.1:8105/mcp", False)])
def test_our_brain_with_this_machine_spelled_by_its_address_is_still_ours(
    machine: Any, brain: dict[str, Path], serve: Serve, url: str, ours: bool
) -> None:
    shipped = {"type": "http", "url": "http://localhost:8104/mcp"}
    (brain["profiles"] / "dc-base" / ".claude" / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"agentibrain": shipped}})
    )
    _commit(brain["bundle"], "ship a brain of this machine")
    _put("claude", "agentibrain", {**shipped, "url": url})
    state = machine._load_state()
    state["foreign_mcp_servers"] = ["agentibrain"]
    machine._save_state(state)
    serve("on")
    _install(machine, "claude")

    assert ("agentibrain" not in _servers("claude")) is ours
    assert ("agentibrain" not in machine._load_state()["foreign_mcp_servers"]) is ours


@pytest.mark.feature("brain-server-installed-home")
def test_a_codex_brain_of_the_users_own_stays_where_no_profile_ships_one(
    machine: Any, brain: dict[str, Path], serve: Serve
) -> None:
    (brain["profiles"] / "dc-base" / ".claude" / ".mcp.json").unlink()
    _commit(brain["bundle"], "ship no brain server")
    _put("codex", "agentibrain", {"url": "https://mine.example.test/mcp"})
    serve("on")
    _install(machine, "codex")

    assert _servers("codex")["agentibrain"]["url"] == "https://mine.example.test/mcp"


@pytest.mark.feature("brain-server-installed-home")
def test_the_approval_and_the_filter_of_the_direct_brain_follow_its_tools_in_codex(
    machine: Any, brain: dict[str, Path], serve: Serve
) -> None:
    spec = {**DIRECT, "disabled_tools": ["brain_ingest"], "default_tools_approval_mode": "approve"}
    (brain["profiles"] / "dc-base" / ".claude" / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"agentibrain": spec}})
    )
    _commit(brain["bundle"], "filter the brain")
    serve("on")
    _install(machine, "codex")

    shared = _servers("codex")["agentihooks"]
    assert shared["disabled_tools"] == ["brain_brain_ingest"]
    assert shared["tools"]["brain_kb_search"] == {"approval_mode": "approve"}


@pytest.mark.feature("brain-server-installed-home")
def test_a_filtered_direct_brain_stays_in_claude_whose_list_holds_no_filter(
    machine: Any, brain: dict[str, Path], serve: Serve
) -> None:
    spec = {**DIRECT, "disabled_tools": ["brain_ingest"]}
    (brain["profiles"] / "dc-base" / ".claude" / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"agentibrain": spec}})
    )
    _commit(brain["bundle"], "filter the brain")
    serve("on")
    _install(machine, "claude")

    assert _servers("claude")["agentibrain"]["url"] == DIRECT["url"]
