"""agentihooks doctrine reload tells each running session once which documents changed, in at most 2,000 characters."""

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.context import rules_refresh
from hooks.context.injection_budget import units
from scripts import mcp_daemon
from scripts.doctrine import cli
from tests.mcp_homes import write_home
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.profiles.test_native_install import machine as machine
from tests.profiles.test_reload_notice import server as server
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

pytestmark = pytest.mark.xdist_group("mcp-sdk")

BANNER = "=== PROFILE RELOADED ==="
ADDRESS = "doctrine://anton-core-ci/2.1"


def _index(root: Path, docs: dict[str, str]) -> Any:
    return rules_refresh.home_index(write_home(root, docs))


@pytest.fixture
def sessions(machine: Any, disclosed: Path, server: list[str], monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Two live sessions of one role on the same home, which is the home the command runs from."""
    homes = {"s1": disclosed, "s2": disclosed}
    monkeypatch.setattr("hooks.context.broadcast._load_sessions", lambda: dict.fromkeys(homes, {"status": "alive"}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(disclosed))
    return homes


@pytest.fixture
def heard(
    sessions: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Callable[[str], str]:
    def told(session: str) -> str:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(sessions[session]))
        capsys.readouterr()
        rules_refresh.maybe_inject(session)
        return capsys.readouterr().out

    return told


def _change(world: dict[str, Path], old: str, new: str) -> None:
    manifesto = world["bundle"] / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md"
    text = manifesto.read_text()
    assert old in text
    manifesto.write_text(text.replace(old, new))
    _commit(world["bundle"], f"{old} becomes {new}")


def _marker(profile: str = "engineer") -> dict[str, Any]:
    from hooks import config

    return json.loads((config.AGENTIHOOKS_HOME / "force_refresh" / f"rules-{profile}.json").read_text())


@pytest.mark.feature("doctrine-reload")
def test_the_notice_names_the_changed_added_and_removed_ids_with_their_addresses(tmp_path: Path) -> None:
    before = _index(tmp_path / "old", {"CI-MANIFESTO#3.1": "## 3.1 A\n", "rule/same": "S\n", "rule/gone": "G\n"})
    after = _index(tmp_path / "new", {"CI-MANIFESTO#3.1": "## 3.1 B\n", "rule/same": "S\n", "skill/new": "N\n"})

    lines = rules_refresh.doctrine_change_notice(before, after).splitlines()

    first = lines.index("Changed: 1")
    assert lines[first : first + 6] == [
        "Changed: 1",
        "  ci.3.1 → doctrine://ci/3.1",
        "Added: 1",
        "  skill/new → doctrine://skill/new",
        "Removed: 1",
        "  rule/gone → doctrine://rule/gone",
    ]
    assert not any("rule/same" in line for line in lines)
    assert any(str(tmp_path / "new") in line for line in lines)


@pytest.mark.parametrize(
    "folder",
    ["home", ("a long folder name " * 10).strip(), "/".join(["a long nested folder"] * 100)],
    ids=["short path", "long path", "deep path"],
)
@pytest.mark.feature("doctrine-reload")
def test_the_notice_stays_within_2000_characters_and_counts_what_it_leaves_out(tmp_path: Path, folder: str) -> None:
    docs = {f"rule/a-rule-with-a-longer-name-{number:03d}": "OLD\n" for number in range(150)}
    before = _index(tmp_path / "old", {**docs, "rule/gone": "G\n"})
    after = _index(tmp_path / folder, {**dict.fromkeys(docs, "NEW\n"), "rule/added": "A\n"})

    notice = rules_refresh.doctrine_change_notice(before, after)

    assert units(notice) <= 2_000
    told = sum(line.startswith("  rule/a-rule") for line in notice.splitlines())
    assert told > 5
    assert "Changed: 150" in notice and f"  and {150 - told} more" in notice
    assert "doctrine://rule/added" in notice and "doctrine://rule/gone" in notice
    assert notice.endswith("=== END PROFILE RELOADED ===")
    assert "read resource doctrine://<id>" in notice
    assert "agentihooks doctrine" not in notice


@pytest.mark.feature("doctrine-reload")
def test_every_address_of_the_index_is_one_the_server_serves(disclosed: Path) -> None:
    from hooks.mcp._library import LIBRARY
    from scripts.mcp_serving.doctrine import entries

    index = rules_refresh.home_index(disclosed)
    assert index is not None and "anton-core-ci.2.1" in index["docs"]
    served = {entry.id: entry.uri for entry in entries(LIBRARY.home(disclosed))}
    assert {id: address for id, (address, _) in index["docs"].items()}.items() <= served.items()


@pytest.mark.feature("doctrine-reload")
def test_a_reload_marks_the_change_and_each_pending_session_receives_it_once(
    doctrine_world: dict[str, Path], sessions: dict[str, Path], heard: Callable[[str], str], server: list[str]
) -> None:
    _change(doctrine_world, "TWO ONE MARKER", "TWO ONE CHANGED")

    assert cli.main(["reload"]) == 0

    marker = _marker()
    assert marker["pending"] == ["s1", "s2"]
    assert units(marker["payload"]) <= 2_000
    assert f"Changed: 1\n  anton-core-ci.2.1 → {ADDRESS}\n" in marker["payload"]
    assert "TWO ONE CHANGED" not in marker["payload"] and "SECURITY FLOOR MARKER" not in marker["payload"]
    for session in sessions:
        assert marker["payload"] in heard(session)
        assert heard(session) == ""
    assert not (rules_refresh._marker_path("engineer")).exists()
    assert server == [mcp_daemon.RELOAD_PATH]


@pytest.mark.feature("doctrine-reload")
def test_a_session_that_missed_a_reload_hears_both_changes_at_the_next(
    doctrine_world: dict[str, Path], heard: Callable[[str], str]
) -> None:
    _change(doctrine_world, "TWO ONE MARKER", "TWO ONE CHANGED")
    cli.main(["reload"])
    assert ADDRESS in heard("s1")
    _change(doctrine_world, "FIVE MARKER", "FIVE CHANGED")
    cli.main(["reload"])

    told = heard("s2")
    assert ADDRESS in told and "doctrine://anton-core-ci/5" in told
    assert "doctrine://anton-core-ci/5" in heard("s1")


@pytest.mark.feature("doctrine-reload")
def test_a_text_rendered_after_the_marker_is_told_at_the_next_reload(
    doctrine_world: dict[str, Path], heard: Callable[[str], str]
) -> None:
    from scripts.profiles import render

    cli.main(["reload"])
    _change(doctrine_world, "TWO ONE MARKER", "TWO ONE CHANGED")
    render.render_claude("engineer", force=True)
    assert ADDRESS not in heard("s1")
    cli.main(["reload"])
    assert ADDRESS in heard("s1")


@pytest.mark.feature("doctrine-reload")
def test_every_other_home_of_the_machine_is_marked_with_its_own_change(
    doctrine_world: dict[str, Path], sessions: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import render

    other = render.render_claude("dc-base")
    assert other is not None
    _change(doctrine_world, "TWO ONE MARKER", "TWO ONE CHANGED")

    assert cli.main(["reload"]) == 0

    assert _marker("dc-base")["home"] == "dc-base"
    for profile in ("engineer", "dc-base"):
        assert ADDRESS in _marker(profile)["payload"]


@pytest.mark.feature("doctrine-reload")
def test_a_reload_removes_the_old_catalog_folder_and_a_dry_run_keeps_it(sessions: dict[str, Path]) -> None:
    from hooks import config

    catalog = config.AGENTIHOOKS_HOME / "mcp-catalog"
    _write(catalog / "tools" / "one.json", "{}")

    assert cli.main(["reload", "--dry-run"]) == 0
    assert catalog.is_dir()
    assert not rules_refresh._marker_path("engineer").exists()

    assert cli.main(["reload"]) == 0
    assert not catalog.exists()
    assert cli.main(["reload"]) == 0


@pytest.mark.feature("doctrine-reload")
def test_clear_takes_the_pending_marker_back(sessions: dict[str, Path], heard: Callable[[str], str]) -> None:
    cli.main(["reload"])
    assert cli.main(["reload", "--clear"]) == 0
    assert heard("s1") == ""


@pytest.mark.feature("doctrine-reload")
def test_refresh_rules_names_the_new_command_and_does_its_work(
    machine: Any,
    doctrine_world: dict[str, Path],
    sessions: dict[str, Path],
    server: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _change(doctrine_world, "TWO ONE MARKER", "TWO ONE CHANGED")
    capsys.readouterr()

    machine._cmd_refresh_rules(argparse.Namespace(profile=None, clear=False, dry_run=False))

    assert "agentihooks doctrine reload" in capsys.readouterr().out.splitlines()[0]
    assert ADDRESS in _marker()["payload"]
    assert server == [mcp_daemon.RELOAD_PATH]


@pytest.mark.feature("doctrine-reload")
def test_whole_rules_go_only_to_a_home_with_the_switch_off(
    machine: Any,
    doctrine_world: dict[str, Path],
    server: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.profiles import render

    collected: list[Path] = []
    collect = rules_refresh.collect_profile_rules

    def noted(rules: Path, *files: Path) -> str:
        collected.append(rules.parent)
        return collect(rules, *files)

    monkeypatch.setattr(rules_refresh, "collect_profile_rules", noted)
    monkeypatch.setattr("hooks.context.broadcast._load_sessions", lambda: {"s1": {"status": "alive"}})
    for switch in ("off", "on"):
        manifest = doctrine_world["profiles"] / "engineer" / "profile.yml"
        manifest.write_text(f"name: engineer\nextends: [dc-base, package:engineer]\ndisclosure: {switch}\n")
        _commit(doctrine_world["bundle"], f"disclosure {switch}")
        home = render.render_claude("engineer", force=True)
        assert home is not None
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
        collected.clear()
        assert cli.main(["reload"]) == 0
        capsys.readouterr()
        rules_refresh.maybe_inject("s1")
        out = capsys.readouterr().out
        assert bool(collected) is (switch == "off")
        assert ("=== PROFILE RULES REFRESH ===" in out) is (switch == "off")
        assert (BANNER in out) is (switch == "on")


@pytest.mark.feature("doctrine-reload")
def test_a_home_whose_index_cannot_be_read_gets_the_notice_without_ids(
    doctrine_world: dict[str, Path], sessions: dict[str, Path], disclosed: Path, heard: Callable[[str], str]
) -> None:
    _change(doctrine_world, "TWO ONE MARKER", "TWO ONE CHANGED")
    (disclosed / "doctrine" / "docs").rename(disclosed / "doctrine" / "gone")
    assert rules_refresh.home_index(disclosed) is None
    assert cli.main(["reload"]) == 0
    told = heard("s1")
    assert BANNER in told and "Changed:" not in told and "doctrine://anton-core-ci" not in told
