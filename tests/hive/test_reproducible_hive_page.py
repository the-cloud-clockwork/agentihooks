"""The reproducible hive page points at hive create and hive remove only; every other hive command has its own page."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REFERENCE = Path(__file__).resolve().parents[2] / "docs" / "reference"
PAGE = REFERENCE / "reproducible-hive.md"
BY_HAND = REFERENCE / "hive-by-hand.md"
SUBCOMMANDS = re.compile(r"(?:agentihooks |`)hive ([a-z]+(?:-[a-z]+)*)")
OTHER_TOOLS = ("kubectl -", "hive-reproduce", "python -m", "herdr machine", "helm ")
MOVED = (
    "## Invite a member by hand",
    "## Give a hive made before the rule its code",
    "## Time a run from namespace to a healthy engineer",
    "## Check by hand",
)


@pytest.mark.feature("reproducible-hive-two-commands")
def test_the_page_names_hive_create_and_hive_remove_and_no_other_hive_command() -> None:
    assert set(SUBCOMMANDS.findall(PAGE.read_text())) == {"create", "remove"}


@pytest.mark.feature("reproducible-hive-two-commands")
@pytest.mark.parametrize("tool", OTHER_TOOLS)
def test_the_page_names_no_other_tool_to_run(tool: str) -> None:
    assert tool not in PAGE.read_text()


@pytest.mark.feature("reproducible-hive-two-commands")
@pytest.mark.parametrize("heading", MOVED)
def test_the_sections_that_left_the_page_stand_on_their_own_page(heading: str) -> None:
    assert heading in BY_HAND.read_text().splitlines()
    assert heading.lstrip("# ") not in {line.lstrip("# ") for line in PAGE.read_text().splitlines()}


@pytest.mark.feature("reproducible-hive-two-commands")
def test_the_page_links_the_page_of_the_other_commands() -> None:
    assert "(hive-by-hand.md)" in PAGE.read_text()
