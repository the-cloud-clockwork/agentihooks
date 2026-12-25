import os
from collections.abc import Callable, Sequence

__all__ = ["BODY_LIMIT", "GENERATED_ROOM", "fit"]

BODY_LIMIT = 125_000
GENERATED_ROOM = 5_000


def fit[Entry](
    entries: Sequence[Entry],
    ranked: Sequence[Entry],
    render: Callable[[list[Entry]], str],
    limit: int,
    tags: tuple[str, str],
    place: str,
) -> str:
    text = render(list(entries))
    compare = f"https://github.com/{os.environ.get('GITHUB_REPOSITORY') or 'the-cloud-clockwork/agentihooks'}/compare"
    left = 0
    while len(text) > limit and left < len(ranked):
        left += 1
        kept = {id(entry) for entry in ranked[: len(ranked) - left]}
        text = render([entry for entry in entries if id(entry) in kept]) + (
            f"{left} older {'entry was' if left == 1 else 'entries were'} left out to fit the size GitHub accepts; "
            f"[every entry of this release]({compare}/{'...'.join(tags)}) stands in {place}.\n"
        )
    return text
