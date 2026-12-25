"""Whether text the operator wrote and has not sent stands in the input line of a master's pane on this machine."""

import subprocess
from collections.abc import Mapping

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
