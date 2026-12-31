import re
from pathlib import Path

import pytest

from scripts import cli_help

ROOT = Path(__file__).resolve().parents[2]
PLACES = ("index.md", "CLAUDE.md", "docs/**/*.md", "profiles/**/*.md")
MANIFEST = re.compile(r"\b(?:profile|command)\.yml\b")
DECLARATION = "agent_class:"
MENTIONS = {
    "docs/reference/cli-commands.md",
    "docs/reference/index.md",
    "profiles/package/skills/agentihooks-toolbelt/SKILL.md",
}


def pages() -> dict[str, str]:
    found = {path for place in PLACES for path in ROOT.glob(place)}
    texts = {path.relative_to(ROOT).as_posix(): " ".join(path.read_text(encoding="utf-8").split()) for path in found}
    return {name: text for name, text in texts.items() if MANIFEST.search(text)}


@pytest.mark.feature("agent-class-count")
def test_every_page_that_names_a_manifest_shows_the_class_it_declares() -> None:
    silent = {name for name, text in pages().items() if DECLARATION not in text}
    assert silent == MENTIONS, "show the otel.agent_class example, or list a page that instructs nobody in MENTIONS"


@pytest.mark.feature("agent-class-count")
def test_a_page_that_names_the_fallback_names_the_swarm_lane_first() -> None:
    wrong = {
        name
        for name, text in pages().items()
        if DECLARATION in text and "unclassified" in text and "swarm lane" not in text
    }
    assert wrong == set(), "without a class an agent counts under its swarm lane, else as unclassified"


@pytest.mark.feature("agent-class-count")
def test_the_printed_profile_layout_shows_the_class() -> None:
    assert MANIFEST.search(cli_help.USAGE)
    assert DECLARATION in cli_help.USAGE
