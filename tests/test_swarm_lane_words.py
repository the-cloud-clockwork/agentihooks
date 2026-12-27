"""The packaged texts say how a master uses swarm lanes, and every lane command a text or page shows is one the code takes."""

import re
import shlex
import shutil
from pathlib import Path

import pytest

from scripts.feature_checks import swarm_lane_words as check
from scripts.swarm import fresh_proof, lane_settings
from scripts.swarm.cli import build_parser as swarm_parser
from scripts.swarm_ledger import ledger_swarm_lane
from scripts.swarm_ledger.ledger import build_parser as ledger_parser

pytestmark = pytest.mark.unit

DOCS = Path(__file__).resolve().parents[1] / "docs"
PAGES = (
    *(check.PACKAGE / name for name in check.WORDS if "planner" not in name),
    DOCS / "pillars" / "swarm.md",
    DOCS / "reference" / "cli-commands.md",
    DOCS / "reference" / "configuration.md",
)
LANED = re.compile(r"lane-weights=|lane-[1-3]-intent=|swarm_lane=|--swarm-lane")
PARTS = [(name, part) for name, parts in check.WORDS.items() for part in parts]
SWARM_PAGE = DOCS / "pillars" / "swarm.md"


def _lane_commands(page: Path) -> list[list[str]]:
    text = page.read_text(encoding="utf-8")
    spans = [*re.findall(r"`([^`\n]+)`", text), *(line.strip() for line in text.splitlines())]
    return [
        shlex.split(span, comments=True)
        for span in dict.fromkeys(spans)
        if span.startswith("agentihooks ") and LANED.search(span)
    ]


def _section(heading: str) -> str:
    return " ".join(SWARM_PAGE.read_text(encoding="utf-8").split(f"\n## {heading}\n")[1].split("\n## ")[0].split())


@pytest.mark.feature("swarm-lane-words")
def test_the_registered_check_passes_on_the_shipped_texts() -> None:
    assert fresh_proof.CHECKS["swarm-lane-words"] is check.stated
    assert check.missing() == []
    assert check.stated() is True


@pytest.mark.parametrize(("name", "part"), PARTS)
@pytest.mark.feature("swarm-lane-words")
def test_the_check_names_a_part_a_text_no_longer_says(tmp_path: Path, name: str, part: str) -> None:
    for shipped in check.WORDS:
        (tmp_path / shipped).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(check.PACKAGE / shipped, tmp_path / shipped)
    assert check.missing(tmp_path) == []
    text = " ".join((tmp_path / name).read_text(encoding="utf-8").split())
    (tmp_path / name).write_text(re.sub(re.escape(part), "", text, flags=re.IGNORECASE), encoding="utf-8")

    assert f"{name}: {part}" in check.missing(tmp_path)


@pytest.mark.parametrize("page", PAGES, ids=lambda page: f"{page.parent.name}/{page.name}")
@pytest.mark.feature("swarm-lane-words")
def test_every_lane_command_a_page_shows_is_one_the_code_takes(page: Path) -> None:
    commands = _lane_commands(page)

    assert commands
    for _, tool, *argv in commands:
        {"swarm": swarm_parser, "api": ledger_parser}[tool]().parse_args(argv)
        for key, _, value in (word.partition("=") for word in argv if "=" in word):
            if key in lane_settings.KEYS:
                changed = lane_settings.change(key, value, {}, {})
                weights = changed.get("lane_weights", list(lane_settings.DEFAULT_WEIGHTS))
                assert lane_settings.refusal(weights, changed.get("lane_intents", {})) == "", argv
            if key == ledger_swarm_lane.FIELD:
                assert int(value) in ledger_swarm_lane.LANES, argv


@pytest.mark.feature("swarm-lane-words")
def test_the_swarm_page_says_rank_and_focus_act_inside_a_lane() -> None:
    assert "A rank acts inside a swarm lane (see [Swarm lanes](#swarm-lanes))" in _section("Queue rank")
    assert "A focus acts inside a swarm lane" in _section("Focus")
    assert "[swarm lanes](#swarm-lanes)" in _section("Focus")


@pytest.mark.feature("swarm-lane-words")
def test_the_swarm_page_says_when_a_master_opens_a_lane() -> None:
    assert [part for part in check.RULE[:3] if part not in _section("Swarm lanes").lower()] == []
