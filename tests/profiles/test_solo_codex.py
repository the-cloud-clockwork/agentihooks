"""Codex gets a profile's text, rules and agents through the folder's own .codex files, and no AGENTS.md is touched."""

import tomllib
from pathlib import Path

import pytest

from scripts.profiles import solo, solo_links

CONFIG = ".codex/config.toml"
RULE = "---\nalwaysApply: true\n---\n\nalways this rule\n"
ON_DEMAND = "---\npaths:\n  - '**/*.mov'\n  - '**/film/**'\n---\n\nonly for films\n"
AGENT = "---\nname: cutter\ndescription: cuts films\n---\nYou cut films.\n"
BLOCK = [
    "<!-- profile film -->",
    "the profile's own text",
    "always this rule",
    "Before work that touches `**/*.mov`, `**/film/**`, read `{source}` and follow it.",
    "<!-- end of profile film -->",
]


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def film(tmp_path: Path) -> Path:
    profile = tmp_path / "repo" / "profiles" / "film"
    _write(profile / "CLAUDE.md", "the profile's own text\n")
    _write(profile / ".claude" / "rules" / "a.md", RULE)
    _write(profile / ".claude" / "rules" / "b.md", ON_DEMAND)
    _write(profile / ".claude" / "agents" / "cutter.md", AGENT)
    _write(profile / ".claude" / "agents" / "notes.md", "no agent, only notes\n")
    return profile


@pytest.fixture
def agent(tmp_path: Path) -> Path:
    folder = tmp_path / "repo" / "agent"
    folder.mkdir(parents=True)
    return folder


def _instructions(agent: Path) -> str:
    return tomllib.loads((agent / CONFIG).read_text())["developer_instructions"]


def _block(film: Path) -> str:
    return "\n\n".join(BLOCK).format(source=film / ".claude/rules/b.md")


def test_codex_gets_the_text_and_the_rules_and_reads_a_rule_with_paths_on_demand(film: Path, agent: Path) -> None:
    _write(agent / "AGENTS.md", "the agent's own text\n")

    solo.link(agent, str(film), target="codex")

    assert _instructions(agent) == _block(film)
    assert (agent / "AGENTS.md").read_text() == "the agent's own text\n"
    assert not (agent / "AGENTS.override.md").exists()


def test_the_folders_own_instructions_stay_in_front_and_come_back(film: Path, agent: Path) -> None:
    own = '# mine\ndeveloper_instructions = "own words"\n\n[features]\nown = true\n'
    _write(agent / CONFIG, own)

    solo.link(agent, str(film), target="codex")
    assert _instructions(agent) == f"own words\n\n{_block(film)}"

    solo.unlink(agent, "film")
    assert (agent / CONFIG).read_text() == own


def test_words_added_around_the_block_survive_an_unlink(film: Path, agent: Path) -> None:
    solo.link(agent, str(film), target="codex")
    path = agent / CONFIG
    path.write_text(
        path.read_text().replace("<!-- end of profile film -->", "<!-- end of profile film -->\n\nadded later")
    )

    solo.unlink(agent, "film")

    assert _instructions(agent) == "added later"


def test_two_profiles_stand_side_by_side_and_leave_alone(film: Path, agent: Path) -> None:
    other = film.parent / "other"
    _write(other / "CLAUDE.md", "other text\n")
    solo.link(agent, str(film), target="codex")
    solo.link(agent, str(other), target="codex")
    assert _instructions(agent).startswith(f"{_block(film)}\n\n<!-- profile other -->")

    solo.unlink(agent, "film")

    assert _instructions(agent) == "<!-- profile other -->\n\nother text\n\n<!-- end of profile other -->"


def test_a_native_codex_text_takes_the_place_of_the_claude_one(film: Path, agent: Path) -> None:
    _write(film / ".codex" / "AGENTS.md", "for codex only\n")

    solo.link(agent, str(film), target="codex")

    assert "for codex only" in _instructions(agent)
    assert "the profile's own text" not in _instructions(agent)


def test_an_agent_becomes_a_codex_agent_file_and_follows_its_source(film: Path, agent: Path) -> None:
    solo.link(agent, str(film), target="codex")

    path = agent / ".codex" / "agents" / "cutter.toml"
    assert tomllib.loads(path.read_text()) == {
        "name": "cutter",
        "description": "cuts films",
        "developer_instructions": "You cut films.",
    }
    assert [p.name for p in path.parent.iterdir()] == ["cutter.toml"]

    link = solo_links.read_record(agent).links[".codex/agents/cutter.toml"]
    assert not solo_links.outdated(link)
    _write(film / ".claude" / "agents" / "cutter.md", AGENT.replace("You cut", "You trim"))
    assert solo_links.outdated(link)
    solo.init_here(agent)
    assert "You trim films." in path.read_text()

    solo.unlink(agent, "film")
    assert list(agent.iterdir()) == []


def test_a_link_for_claude_only_writes_nothing_for_codex(film: Path, agent: Path) -> None:
    solo.link(agent, str(film), target="claude")

    assert not (agent / ".codex").exists()


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("---\npaths: '*.mov'\n---\nbody\n", "Before work that touches `*.mov`"),
        ("---\npaths: [\n---\nbody\n", "body"),
        ("--- no header\nbody\n", "--- no header\nbody"),
    ],
)
def test_a_rule_header_is_read_with_care(film: Path, agent: Path, text: str, shown: str) -> None:
    _write(film / ".claude" / "rules" / "a.md", text)

    solo.link(agent, str(film), target="codex")

    assert f"\n\n{shown}" in _instructions(agent)
