"""The operator's order comments stand word for word in the code that counts and names hives."""

from pathlib import Path

import pytest

from scripts.no_comments import ORDER_PREFIX

ROOT = Path(__file__).resolve().parents[1]
COUNT = (
    f"{ORDER_PREFIX} A hive always shows the total of its agents. An agent counts as running from the moment it is "
    "triggered and its new Claude or Codex session starts, even while it still reads its instructions. Never any "
    "mathematics on this page."
)
NAME = (
    f"{ORDER_PREFIX} Every hive carries a random four character code like jr63, on the page, in herdr and everywhere "
    "else, every time. Never a number or a count."
)
PLACES = {
    "scripts/swarm_ledger/api/monitor.py": {"def labels(": NAME, "def seats(": COUNT},
    "scripts/swarm_ledger/static/home/monitor.js": {"function paint(": COUNT},
    "scripts/hive/names.py": {"def fresh(": NAME},
    "scripts/hive/registry.py": {"def _own_name(": NAME},
}


def orders(source: str, marker: str) -> dict[str, str]:
    """Each order comment of a source, its lines joined, by the top level function it stands in."""
    found: dict[str, str] = {}
    owner, open_block = "", False
    for line in source.splitlines():
        text = line.strip()
        if line.startswith(("def ", "function ")):
            owner = line[: line.index("(") + 1]
        if not text.startswith(marker):
            open_block = False
            continue
        words = text.removeprefix(marker).strip()
        if open_block:
            found[owner] += f" {words}"
        elif words.startswith(ORDER_PREFIX):
            found[owner], open_block = words, True
    return found


@pytest.mark.feature("operator-order-comments-stand")
@pytest.mark.parametrize("name", PLACES)
def test_every_operator_order_comment_stands_word_for_word(name: str) -> None:
    marker = "//" if name.endswith(".js") else "#"
    assert orders((ROOT / name).read_text(), marker) == PLACES[name], (
        f"{name}: an operator order comment was changed, moved or removed; only the operator's own words may do that"
    )
