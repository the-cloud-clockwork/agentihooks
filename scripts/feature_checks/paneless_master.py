"""Live check that a master whose process runs on after its pane is gone is held as gone after the minutes of the outage
pass, and is resumed only once that process ended, while a master with a pane, one inside a tool call and any master of
a silent herdr stay, asked of the installed rule over a stand in store."""

from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

SLUG, NAME, PANE = "probe", "probe-master", "w0:p0"
NOW = 1_800_000_000_000
MINUTE_MS = 60_000
CLOSED, OPEN, SILENT = "closed", "open", "silent"


class _Keys(dict[str, Any]):
    """The keys of one swarm."""

    def set(self, key: str, value: Any, nx: bool = False, **_kept: Any) -> None:
        if not (nx and key in self):
            self[key] = value

    def delete(self, key: str) -> None:
        self.pop(key, None)


def _key(*parts: str) -> str:
    return ":".join(parts)


def _agent() -> Any:
    from scripts.swarm.store import MASTER, AgentRecord

    return AgentRecord(NAME, MASTER, MASTER, seat=f"master@{SLUG}", state="working", pane_id=PANE)


def _store() -> Any:
    store: Any = MagicMock(redis=_Keys())
    store.key.side_effect = _key
    return store


def _herdr(pane: str) -> Any:
    from scripts.herdr_host import HerdrError

    def answer(args: list[str], _environ: dict[str, str]) -> dict[str, Any]:
        if pane == SILENT:
            raise HerdrError("no herdr server is running")
        if pane == CLOSED:
            raise HerdrError(f"{args[0]} {args[2]} not found")
        return {"pane": {"pane_id": PANE, "tab_id": "", "workspace_id": ""}}

    return answer


def _held(pane: str, calls: tuple[str, ...] = (), minutes: tuple[int, ...] = (0, 5)) -> list[bool]:
    """Whether each pass, ``minutes`` after the first, holds a live master with that ``pane`` and open calls as gone."""
    from scripts import herdr_host
    from scripts.gates import quiet
    from scripts.swarm import lost_pane, operator_grace, runtime
    from scripts.swarm.health import activity

    store, agent = _store(), _agent()
    with ExitStack() as patched:
        for swapped in (
            patch.dict("os.environ", {"AGENTIHOOKS_MASTER_DOWN_MINUTES": "5"}),
            patch.object(runtime, "_pane_process", return_value=SimpleNamespace(pid=1, start_time=1)),
            patch.object(lost_pane, "_carrying", return_value=1),
            patch.object(herdr_host, "_cli", _herdr(pane)),
            patch.object(activity, "open_calls", return_value=list(calls)),
            patch.object(quiet, "declared_wait", return_value=False),
            patch.object(operator_grace, "keeps", return_value=False),
        ):
            patched.enter_context(swapped)
        return [lost_pane.due(store, SLUG, agent, NOW + minute * MINUTE_MS) for minute in minutes]


def _resumes(process_left: bool) -> bool:
    """Whether the seat goes on to its resume once the process was ended, or is still there."""
    from scripts.swarm import lost_pane, master_lock, reaper, retire_watch
    from scripts.tick.steps import agents

    calls: Any = MagicMock()
    calls.retire.return_value = True
    judging: Any = SimpleNamespace(slug=SLUG, store=_store(), runtime=calls, now_ms=NOW)
    with ExitStack() as patched:
        for swapped in (
            patch.object(master_lock, "held", return_value=nullcontext("")),
            patch.object(reaper, "scratch_homes", return_value=[]),
            patch.object(retire_watch, "failed"),
            patch.object(lost_pane, "holds", return_value=False),
            patch.object(lost_pane, "orphan", return_value=SimpleNamespace(pid=1, start_time=1)),
            patch.object(lost_pane, "_carrying", return_value=int(process_left)),
            patch.object(agents, "_missing", return_value=["resumed"]),
        ):
            patched.enter_context(swapped)
        return "resumed" in agents._end_paneless(judging, _agent())  # pyright: ignore[reportPrivateUsage]


def resumed() -> bool:
    """Whether a master without a pane is held as gone after five minutes and resumed once ended, and no other is."""
    gone = _held(CLOSED, minutes=(0, 4, 5)) == [False, False, True]
    kept = [_held(OPEN), _held(SILENT), _held(CLOSED, ("toolu_1",))]
    return gone and not any(map(any, kept)) and _resumes(False) and not _resumes(True)
