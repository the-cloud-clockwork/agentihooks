"""Live check that the pages of a saved seat brief are sized from the bytes of the lines they hold, so a brief with one
long line that fits the output budget is one page."""

from unittest.mock import patch

TOKENS = 1000


def sized() -> bool:
    """Whether a fitting brief is one page, and of a longer one every page fits while one line more would not."""
    from scripts.gates import first_read

    budget = TOKENS * first_read.CODEX_BYTES_PER_TOKEN * 3 // 4
    brief = ["λ" * 450, *["s" * 20] * 90]
    longer = brief * 3
    sizes = [len(line.encode()) + 1 for line in longer]

    def most(lines: int) -> int:
        """The bytes of the largest run of this many lines of the longer brief."""
        return max(sum(sizes[at : at + lines]) for at in range(len(sizes) - lines + 1))

    with patch.object(first_read, "_codex_output_tokens", return_value=TOKENS):
        whole = first_read.page_lines("\n".join(brief) + "\n")
        page = first_read.page_lines("\n".join(longer) + "\n")
    return whole == len(brief) and most(page) <= budget < most(page + 1)
