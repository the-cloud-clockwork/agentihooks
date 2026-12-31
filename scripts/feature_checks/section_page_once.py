"""Live check that a page of a ledger section is sized by its rows once, not again for every row it grows by, asked of
the installed code over made up rows."""

from unittest.mock import patch

ROWS = 50


def sized_once() -> bool:
    """Whether a full page serializes less than twice its own size on the way."""
    from scripts.swarm_ledger.api import resources

    serialized: list[int] = []
    size_of = resources.reply_size

    def counted(reply: object) -> int:
        serialized.append(size_of(reply))
        return serialized[-1]

    rows = [{"id": f"r{number}", "text": "x" * 500} for number in range(ROWS)]
    with patch.object(resources, "reply_size", counted):
        page = resources.section_page(rows, {})
    return page["data"] == rows and 0 < sum(serialized) < 2 * size_of(page)
