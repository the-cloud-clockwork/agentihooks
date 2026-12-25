"""No guide tells the reader to run redis-cli: the swarm's keys are in NATS and agentihooks swarm-key reads one."""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
CLIENT = "redis-cli"


def lines_naming_the_client(text: str) -> list[int]:
    return [number for number, line in enumerate(text.splitlines(), 1) if CLIENT in line]


@pytest.mark.feature("swarm-key-reader")
def test_a_planted_line_is_found() -> None:
    page = (
        "Read it:\n\n```bash\nredis-cli GET a:b\n```\n\n| Read it with `redis-cli HGETALL a` |\nThe Redis key `a:b`.\n"
    )
    assert lines_naming_the_client(page) == [4, 7]


@pytest.mark.feature("swarm-key-reader")
def test_no_guide_tells_the_reader_to_run_the_redis_client() -> None:
    pages = [*sorted((ROOT / "docs").rglob("*.md")), ROOT / "README.md", ROOT / "CLAUDE.md"]
    assert ROOT / "docs/pillars/hives.md" in pages
    hits = [
        f"{page.relative_to(ROOT)}:{number}"
        for page in pages
        for number in lines_naming_the_client(page.read_text(encoding="utf-8"))
    ]
    assert hits == []


@pytest.mark.feature("swarm-key-reader")
def test_the_command_reference_describes_the_command_the_guides_name() -> None:
    assert "## `agentihooks swarm-key`" in (ROOT / "docs/reference/cli-commands.md").read_text(encoding="utf-8")
