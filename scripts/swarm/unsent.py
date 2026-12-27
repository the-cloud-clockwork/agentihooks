"""Whether text the operator wrote and has not sent stands in the input line of a master's pane on this machine."""

import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

from scripts import herdr_host

READ_S = 5


def stands(pane_id: str, environ: Mapping[str, str], slug: str) -> bool:
    """Whether his undimmed text stands there. Claude's faint suggestion, a choice on screen and a text of the swarm
    are not his. A pane that cannot be read counts, one herdr no longer has does not."""
    from hooks.context import operator_words

    if not pane_id or herdr_host.binary() is None:
        return False
    try:
        screen = herdr_host.styled(pane_id, dict(environ), READ_S)
    except (OSError, subprocess.TimeoutExpired):
        return True
    except herdr_host.HerdrError:
        return not herdr_host.gone(pane_id, dict(environ))
    return operator_words.unsent(screen, slug)


def restart(standing: bool, sent: bool, mark: Path, keep: Callable[[], None]) -> None:
    """Start the 300 seconds again with ``keep`` when his text stands at this look, or went away unsent since the last
    one. ``mark`` remembers that it stood, so a later empty look starts nothing; it goes only once ``keep`` is done, so
    a time that could not be written is written at the next look."""
    if standing:
        mark.touch()
        keep()
    elif mark.exists():
        if not sent:
            keep()
        mark.unlink(missing_ok=True)
