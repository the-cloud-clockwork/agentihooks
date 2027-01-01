"""A solo link adds a profile's settings, hooks and tool servers to the folder's own files and takes back only those."""

import json
import os
import tomllib
from pathlib import Path
from typing import Any

import pytest

from scripts.profiles import solo, solo_documents, solo_links
from tests.codex_status_line import ORDERED

SETTINGS = {
    "permissions": {"allow": ["Bash(git status)", "Read(//srv/x)"], "defaultMode": "plan"},
    "env": {"SOLO_VALUE": "from-profile"},
    "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "bash hooks/note.sh"}]}]},
}
SERVERS = {"mcpServers": {"probe": {"command": "probe", "args": ["--fast"]}, "shared": {"command": "theirs"}}}
CODEX = 'model_reasoning_summary = "detailed"\n\n[_agentihooks]\nmcpManualSignIn = true\n\n[features]\nsolo = true\n'
OWN = {
    ".mcp.json": '{\n    "mcpServers": {\n        "shared": {"command": "mine", "args": ["-y", "x"]}\n    }\n}\n',
    ".claude/settings.local.json": '{"permissions": {"allow": ["Bash(git status)"], "defaultMode": "default"}}\n',
    ".codex/config.toml": '# my notes\nmodel = "mine" # keep\n\n[features]\nown = true\n',
}


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    profile = root / "profiles" / "set"
    _write(profile / "hooks" / "note.sh", "true\n")
    _write(profile / ".claude" / "settings.overrides.json", json.dumps(SETTINGS))
    _write(profile / ".claude" / ".mcp.json", json.dumps(SERVERS))
    _write(profile / ".codex" / "config.overrides.toml", CODEX)
    return root


@pytest.fixture
def agent(repo: Path) -> Path:
    folder = repo / "agent"
    folder.mkdir()
    return folder


@pytest.fixture
def owned(agent: Path) -> Path:
    for name, text in OWN.items():
        _write(agent / name, text)
    return agent


def _profile(repo: Path) -> str:
    return str(repo / "profiles" / "set")


def _json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def test_an_empty_folder_gets_every_document_and_loses_them_again(repo: Path, agent: Path) -> None:
    solo.link(agent, _profile(repo))

    settings = _json(agent / ".claude/settings.local.json")
    assert settings["permissions"] == SETTINGS["permissions"]
    assert settings["env"] == SETTINGS["env"]
    command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert command == f"bash {repo / 'profiles/set/hooks/note.sh'}"
    assert settings["enabledMcpjsonServers"] == ["probe", "shared"]
    assert _json(agent / ".mcp.json") == SERVERS
    codex = tomllib.loads((agent / ".codex/config.toml").read_text())
    assert codex["model_reasoning_summary"] == "detailed"
    assert codex["features"] == {"solo": True}
    assert set(codex["mcp_servers"]) == {"probe", "shared"}
    assert "_agentihooks" not in codex

    solo.unlink(agent, "set")
    assert list(agent.iterdir()) == []


def test_the_folders_own_values_and_servers_stay_and_are_named(repo: Path, owned: Path) -> None:
    report = solo.link(owned, _profile(repo))

    assert _json(owned / ".mcp.json")["mcpServers"]["shared"] == {"command": "mine", "args": ["-y", "x"]}
    settings = _json(owned / ".claude/settings.local.json")
    assert settings["permissions"] == {"allow": ["Bash(git status)", "Read(//srv/x)"], "defaultMode": "default"}
    assert settings["enabledMcpjsonServers"] == ["probe"]
    text = (owned / ".codex/config.toml").read_text()
    assert text.startswith('# my notes\nmodel = "mine" # keep\n')
    assert tomllib.loads(text)["features"] == {"own": True, "solo": True}
    kept = {change.at: change.kept for change in report.documents}
    assert kept[".mcp.json"] == ("mcpServers.shared",)
    assert kept[".claude/settings.local.json"] == ("permissions.defaultMode",)


def test_unlink_gives_every_own_file_back_byte_for_byte(repo: Path, owned: Path) -> None:
    solo.link(owned, _profile(repo))
    solo.init_here(owned)
    solo.unlink(owned, "set")

    assert {name: (owned / name).read_text() for name in OWN} == OWN
    assert sorted(path.name for path in owned.iterdir()) == [".claude", ".codex", ".mcp.json"]


def test_unlink_keeps_what_was_added_after_the_link(repo: Path, owned: Path) -> None:
    solo.link(owned, _profile(repo))
    path = owned / ".claude/settings.local.json"
    settings = _json(path)
    settings["permissions"]["allow"].append("Bash(ls)")
    settings["env"]["SOLO_VALUE"] = "changed here"
    path.write_text(json.dumps(settings))

    solo.unlink(owned, "set")

    assert _json(path) == {
        "permissions": {"allow": ["Bash(git status)", "Bash(ls)"], "defaultMode": "default"},
        "env": {"SOLO_VALUE": "changed here"},
    }


LINE = ".codex/config.toml"
HIS = '# mine\n[tui]\nstatus_line = ["thread-name", "model"] # his\nstatus_line_use_colors = true\n'


@pytest.mark.feature("codex-status-line-mandatory")
@pytest.mark.parametrize("own", [False, True])
def test_a_project_gets_the_ordered_status_line_whatever_the_profile_names(repo: Path, agent: Path, own: bool) -> None:
    layer = repo / "profiles/set/.codex/config.overrides.toml"
    layer.write_text('[tui]\nstatus_line = ["model"]\ntheme = "his"\n' if own else "")
    solo.link(agent, _profile(repo), target="codex")
    assert tomllib.loads((agent / LINE).read_text())["tui"] == {
        "status_line": ORDERED,
        **({"theme": "his"} if own else {}),
    }


@pytest.mark.feature("codex-status-line-mandatory")
def test_a_project_with_another_status_line_gets_the_ordered_one_and_its_own_back(repo: Path, agent: Path) -> None:
    _write(agent / LINE, HIS)
    solo.link(agent, _profile(repo), target="codex")
    solo.init_here(agent)
    text = (agent / LINE).read_text()
    assert text.startswith("# mine\n")
    assert tomllib.loads(text)["tui"] == {"status_line": ORDERED, "status_line_use_colors": True}
    solo.unlink(agent, "set")
    assert (agent / LINE).read_text() == HIS


@pytest.mark.feature("codex-status-line-mandatory")
@pytest.mark.parametrize("before", ["", HIS])
def test_unlink_gives_the_old_status_line_back_beside_a_later_edit(repo: Path, agent: Path, before: str) -> None:
    _write(agent / LINE, before)
    solo.link(agent, _profile(repo), target="codex")
    with (agent / LINE).open("a") as config:
        config.write("\n[later]\nkey = 1\n")
    solo.unlink(agent, "set")
    assert tomllib.loads((agent / LINE).read_text()) == {**tomllib.loads(before), "later": {"key": 1}}


def test_only_a_file_the_link_made_is_ignored_by_git(repo: Path, agent: Path) -> None:
    _write(agent / ".mcp.json", OWN[".mcp.json"])

    solo.link(agent, _profile(repo))

    lines = (agent / ".gitignore").read_text().splitlines()
    assert "/.claude/settings.local.json" in lines
    assert "/.codex/config.toml" in lines
    assert "/.mcp.json" not in lines


def test_a_second_run_changes_nothing_and_a_changed_profile_is_followed(repo: Path, owned: Path) -> None:
    solo.link(owned, _profile(repo))
    assert not any(change.changed for change in solo.init_here(owned)[0].documents)

    changed = {"env": {"OTHER": "new"}}
    _write(repo / "profiles/set/.claude/settings.overrides.json", json.dumps(changed))
    solo.init_here(owned)

    settings = _json(owned / ".claude/settings.local.json")
    assert settings["env"] == {"OTHER": "new"}
    assert "hooks" not in settings


def test_a_server_with_a_credential_in_it_is_not_written(repo: Path, agent: Path) -> None:
    fake = "".join(["ghp", "_", "k3J9xQ2mV7bN4cR8tY1w", "Z6pL5sD0fG2hA9eU"])
    leaky = {"mcpServers": {"leaky": {"command": "x", "args": ["--key", fake]}, "fine": {"command": "y"}}}
    _write(repo / "profiles/set/.claude/.mcp.json", json.dumps(leaky))

    solo.link(agent, _profile(repo))

    written = "".join(path.read_text() for path in agent.rglob("*") if path.is_file())
    assert fake not in written
    assert list(_json(agent / ".mcp.json")["mcpServers"]) == ["fine"]


def test_native_codex_servers_take_the_place_of_the_claude_ones(repo: Path, agent: Path) -> None:
    _write(repo / "profiles/set/.codex/mcp.overrides.toml", '[mcpServers.native]\ncommand = "native"\n')

    solo.link(agent, _profile(repo), target="codex")

    assert set(tomllib.loads((agent / ".codex/config.toml").read_text())["mcp_servers"]) == {"native"}
    assert not (agent / ".mcp.json").exists()


def test_two_profiles_share_a_file_and_leave_it_one_by_one(repo: Path, agent: Path) -> None:
    other = {"permissions": {"allow": ["Bash(ls)"], "defaultMode": "acceptEdits"}}
    _write(repo / "profiles/other/.claude/settings.overrides.json", json.dumps(other))
    solo.link(agent, _profile(repo))
    report = solo.link(agent, str(repo / "profiles/other"))
    assert [change.kept for change in report.documents if change.kept] == [("permissions.defaultMode",)]

    solo.unlink(agent, "set")

    assert _json(agent / ".claude/settings.local.json") == {"permissions": {"allow": ["Bash(ls)"]}}
    solo.unlink(agent, "other")
    assert list(agent.iterdir()) == []


@pytest.mark.parametrize("name", list(OWN))
def test_an_unreadable_file_of_the_folder_stops_the_link_before_a_change(repo: Path, owned: Path, name: str) -> None:
    (owned / name).write_text("{ broken")

    with pytest.raises(solo_links.SoloError, match="cannot be read"):
        solo.link(owned, _profile(repo))

    assert not (owned / ".agentihooks").exists()


def test_a_settings_file_that_is_a_link_is_refused(repo: Path, agent: Path) -> None:
    shared = _write(repo / "shared.json", "{}")
    (agent / ".claude").mkdir()
    (agent / ".claude/settings.local.json").symlink_to(shared)

    with pytest.raises(solo_links.SoloError, match="is a link"):
        solo.link(agent, _profile(repo))
    assert shared.read_text() == "{}"


def test_a_file_keeps_its_mode_and_the_record_is_private(repo: Path, owned: Path) -> None:
    (owned / ".mcp.json").chmod(0o600)

    solo.link(owned, _profile(repo))

    assert os.stat(owned / ".mcp.json").st_mode & 0o777 == 0o600
    assert os.stat(owned / solo_links.RECORD).st_mode & 0o777 == 0o600


def test_the_list_names_the_added_keys_and_what_is_not_up_to_date(
    repo: Path, owned: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    solo.link(owned, _profile(repo))
    solo._list(owned)
    shown = capsys.readouterr().out
    assert ".mcp.json holds mcpServers.probe" in shown
    assert "Not up to date" not in shown

    _write(repo / "profiles/set/.claude/settings.overrides.json", "{}")
    solo._list(owned)
    assert "Not up to date" in capsys.readouterr().out


def test_a_profile_with_settings_only_is_worth_a_link(repo: Path, agent: Path) -> None:
    empty = repo / "profiles" / "empty"
    empty.mkdir()

    assert solo_documents.ships(solo._profile(agent, {"path": _profile(repo)}))
    with pytest.raises(solo_links.SoloError, match="holds nothing to link"):
        solo.link(agent, str(empty))
