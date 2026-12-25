import pytest

from scripts.ci_release_notes import fit

pytestmark = pytest.mark.unit

TAGS = ("v1", "v2")
LINE = (
    "{} left out to fit the size GitHub accepts; "
    "[every entry of this release](https://github.com/org/repo/compare/v1...v2) stands in the file.\n"
)


@pytest.mark.parametrize(
    ("limit", "expected"),
    [
        (600, "a" * 200 + "b" * 200 + "c" * 200),
        (599, "a" * 200 + "c" * 200 + LINE.format("1 older entry was")),
        (400, "c" * 200 + LINE.format("2 older entries were")),
        (10, LINE.format("3 older entries were")),
    ],
)
def test_fit_drops_whole_entries_from_the_end_of_the_ranking(
    monkeypatch: pytest.MonkeyPatch, limit: int, expected: str
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "org/repo")
    a, b, c = (letter * 200 for letter in "abc")
    assert fit([a, b, c], [c, a, b], "".join, limit, TAGS, "the file") == expected
