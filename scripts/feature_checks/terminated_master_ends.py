"""Live check that a master terminated on purpose keeps its terminate marker while its retirement refuses or the store
refuses its drop, is resumed by no pass meanwhile, and loses the marker once it is gone, asked of the installed code
over a stand in store."""

from contextlib import ExitStack
from typing import Any
from unittest.mock import MagicMock, patch

SLUG, NAME = "probe", "probe-master"
NOW = 1_800_000_000_000


def _marked_after(retires: list[bool], drops: list[str]) -> tuple[list[bool], bool]:
    """Whether the marker stands after each pass whose retirement and drop answer in turn, and whether one resumed."""
    from scripts.swarm import deliberate_exit, tick
    from scripts.swarm.store import MASTER, AgentRecord
    from scripts.tick.steps import agents

    master = AgentRecord(NAME, MASTER, MASTER, pane_id="w0:p0", state="working")
    marked = {NAME}
    store, runtime = MagicMock(), MagicMock()
    store.agents.return_value = [master]
    runtime.retire.side_effect = retires
    reopen = MagicMock(return_value=True)

    def recorded(_store: Any, _slug: str, name: str) -> bool:
        return name in marked

    def take(_store: Any, _slug: str, name: str) -> bool:
        held = name in marked
        marked.discard(name)
        return held

    left: list[bool] = []
    with ExitStack() as patched:
        for swapped in (
            patch.object(deliberate_exit, "recorded", recorded),
            patch.object(deliberate_exit, "take", take),
            patch.object(tick, "_drop", MagicMock(side_effect=drops)),
            patch.object(tick.dead_resume, "reopen", reopen),
            patch.object(tick.dead_resume, "note_resume"),
            patch.object(tick.retire_watch, "failed"),
            patch.object(tick.reaper, "scratch_homes", return_value=[]),
        ):
            patched.enter_context(swapped)
        for _ in retires:
            agents._lost(SLUG, store, None, runtime, {}, master, NOW)  # pyright: ignore[reportPrivateUsage]
            left.append(bool(marked))
    return left, reopen.called


def kept_until_gone() -> bool:
    """Whether the marker outlives a refused retirement and a refused drop, and no pass resumes the master."""
    from scripts.tick.steps.common import DROP_REFUSED

    return _marked_after([False, False, True, True], [DROP_REFUSED, ""]) == ([True, True, True, False], False)
