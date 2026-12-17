"""A chain with no disclosure key renders the bytes it rendered before progressive disclosure existed."""

import json
import shlex
import sys
import tomllib
from pathlib import Path

import pytest

from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import world as world

GOLDEN = Path(__file__).parent / "golden"


def _expected() -> bytes:
    root = str(Path(__file__).resolve().parents[2])
    script = f"import sys; sys.path.insert(0, {root!r}); from scripts.profiles.binding import main; sys.exit(main(sys.argv[2]))"
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
    return (GOLDEN / "engineer-claude.md").read_bytes().replace(b"<COMMAND>", command.encode())


@pytest.mark.feature("profile-render-without-disclosure-bytes")
def test_a_chain_without_disclosure_renders_the_same_claude_home(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import render

    out = render.render_claude("engineer")
    assert out is not None

    assert (out / "CLAUDE.md").read_bytes() == _expected()
    expected = json.loads((GOLDEN / "engineer-homes.json").read_text())["claude"]
    assert sorted(path.name for path in out.iterdir()) == expected["home"]
    assert sorted(path.name for path in (out / "skills").iterdir()) == expected["skills"]


@pytest.mark.feature("profile-render-without-disclosure-bytes")
def test_a_chain_without_disclosure_renders_the_same_codex_home(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import render

    out = render.render_codex("engineer")
    assert out is not None

    assert (out / "AGENTS.md").read_bytes() == _expected()
    expected = json.loads((GOLDEN / "engineer-homes.json").read_text())["codex"]
    assert sorted(path.name for path in out.iterdir()) == expected["home"]
    assert sorted(path.name for path in (out / "skills").iterdir()) == expected["skills"]
    config = tomllib.loads((out / "config.toml").read_text())
    assert config["project_doc_max_bytes"] == expected["project_doc_max_bytes"]
