import json
from pathlib import Path
from typing import Any

import pytest

from hooks.connectors.settings import settings
from hooks.mcp import _library
from scripts.profiles import doctrine, native, render
from scripts.targets.claude_target import ClaudeAdapter
from scripts.targets.codex_target import CodexAdapter
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world

pytestmark = pytest.mark.unit
FILE = ".agentihooks-connectors.json"


@pytest.mark.feature("connector-profile-key")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_plain_render_keeps_instruction_bytes_and_names_its_connectors(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "project-rules")
    first = render.render(target, "rb-role", force=True)
    assert first is not None
    persona = "CLAUDE.md" if target == "claude" else "AGENTS.md"
    before = (first / persona).read_bytes()
    manifest = world["role"] / "profile.yml"
    manifest.write_text(manifest.read_text() + "connectors: [brain]\n")
    _commit(world["bundle"], "plain connector")
    after = render.render(target, "rb-role", force=True)
    assert after is not None
    assert (after / persona).read_bytes() == before
    assert json.loads((after / FILE).read_text()) == {"connectors": ["brain", "project-rules"]}
    assert not (after / doctrine.DIR / doctrine.INDEX).exists()
    assert set(settings(after)) == {"brain", "project-rules"}


@pytest.mark.feature("connector-profile-key")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_plain_native_install_keeps_instruction_bytes_and_names_its_connectors(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "project-rules")
    adapter = ClaudeAdapter() if target == "claude" else CodexAdapter()
    dirs = render._chain("rb-role")
    installed = native.standing(adapter, dirs)
    installed.install_persona(dirs, [name for name, _ in dirs], world["bundle"])
    persona = "CLAUDE.md" if target == "claude" else "AGENTS.md"
    before = (adapter.home() / persona).read_bytes()
    manifest = world["role"] / "profile.yml"
    manifest.write_text(manifest.read_text() + "connectors: [brain]\n")
    dirs = render._chain("rb-role")
    installed = native.standing(adapter, dirs)
    installed.install_persona(dirs, [name for name, _ in dirs], world["bundle"])
    assert (adapter.home() / persona).read_bytes() == before
    assert json.loads((adapter.home() / FILE).read_text()) == {"connectors": ["brain", "project-rules"]}
    assert not (adapter.home() / doctrine.DIR / doctrine.INDEX).exists()


@pytest.mark.feature("connector-profile-key")
def test_plain_names_reach_hook_settings_and_shared_visibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "project-rules")
    (tmp_path / FILE).write_text(json.dumps({"connectors": ["brain"]}))
    assert set(settings(tmp_path)) == {"brain"}
    assert doctrine.session_home({"CLAUDE_CONFIG_DIR": str(tmp_path)}) == tmp_path
    assert _library.LIBRARY.home(tmp_path).connectors == frozenset({"brain"})
    (tmp_path / FILE).write_text(json.dumps({"connectors": ["other"]}))
    assert _library.LIBRARY.home(tmp_path).connectors == frozenset({"other"})
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "off")
    assert settings(tmp_path) == {}


@pytest.mark.feature("connector-profile-key")
def test_plain_metadata_round_trip_and_bad_names_fail_closed(tmp_path: Path) -> None:
    from hooks.connectors import metadata

    metadata.write(tmp_path, ["brain", "brain"])
    assert metadata.read(tmp_path) == ["brain"]
    (tmp_path / FILE).write_text('{"connectors": [3]}')
    with pytest.raises(ValueError):
        metadata.read(tmp_path)
    assert settings(tmp_path) == {}


@pytest.mark.feature("connector-profile-key")
def test_full_record_keeps_its_settings_over_the_plain_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.connectors import metadata

    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "project-rules")
    (tmp_path / doctrine.DIR).mkdir()
    (tmp_path / doctrine.DIR / doctrine.INDEX).write_text(
        json.dumps(
            {
                "docs": [],
                "connectors": {"brain": {"every": 20, "max_bytes": 12288, "max_chars": 9000}, "project-rules": False},
            }
        )
    )
    metadata.write(tmp_path, ["brain", "project-rules"])
    row = settings(tmp_path)["brain"]
    assert (row.every, row.max_bytes, row.max_chars) == (20, 12288, 9000)
    assert _library.LIBRARY.home(tmp_path).connectors == frozenset({"brain"})
