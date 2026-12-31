import json
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from scripts import master_claude_login as login
from scripts import master_login_renewal as renewal
from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.routing import login_clock
from scripts.routing import login_clock_holders as holders
from scripts.routing import login_clock_state as state
from scripts.swarm import typed_time


def guarded() -> bool:
    now = 1_798_164_000.0
    ends = int((now + 7 * 86_400) * 1000)
    observed = [holders.Snapshot({}, {2: ("",)}, ())]
    collect = holders.snapshot
    shared = memory.open_bus(BusConfig(backend="memory")).state("clock")

    def used(number: int) -> bool:
        return number in observed[0].readers

    def current() -> holders.Snapshot:
        return observed[0]

    with TemporaryDirectory() as folder, ExitStack() as stack:
        for context in (
            patch.object(login.hooks_config, "AGENTIHOOKS_HOME", folder),
            patch.object(login, "logins", return_value={1: "first", 2: "second"}),
            patch.object(login, "refresh_expires", return_value=ends),
            patch.object(login, "refused", return_value=False),
            patch.object(login, "dead", return_value=False),
            patch.object(login, "in_use", side_effect=used),
            patch.object(renewal, "last_try", return_value=None),
            patch.object(typed_time, "last_any", return_value=None),
            patch.object(holders, "snapshot", side_effect=current),
            patch.object(state, "refused_since", return_value=False),
            patch.object(state.swarm_store, "connect", return_value=SimpleNamespace(redis=None)),
            patch.object(state.hive_state, "records", return_value=shared),
        ):
            stack.enter_context(context)
        return _guards(now, folder, observed, collect)


def _occupied(now: float, observed: list[holders.Snapshot]) -> bool:
    if 2 in login_clock.due(now):
        return False
    for reason in ("master on remote", "slave on local", "machine unreadable"):
        observed[0] = holders.Snapshot({1: reason, 2: reason}, {}, ())
        if login_clock.due(now + 8 * 86_400):
            return False
    observed[0] = holders.Snapshot({}, {1: ("",)}, ())
    return 1 in login_clock.due(now)


def _clearance(now: float) -> bool:
    state.begin(1, [], now)
    if 1 in login_clock.due(now + 8 * 86_400):
        return False
    try:
        state.clear(1, "engineer")
    except PermissionError:
        pass
    else:
        return False
    state.clear(1, "master")
    return not state.blocked(1)


def _proof(now: float, folder: str, observed: list[holders.Snapshot]) -> bool:
    transcript = Path(folder) / "reader.jsonl"
    transcript.touch()
    state.begin(1, [str(transcript)], now)
    state.completed(1, now + 1)
    if state.proven():
        return False
    transcript.write_text(
        json.dumps({"type": "assistant", "timestamp": "2026-12-25T02:00:02Z", "message": {"role": "assistant"}}) + "\n"
    )
    if not state.proven():
        return False
    observed[0] = holders.Snapshot({}, {2: ("",)}, ())
    if 2 not in login_clock.due(now):
        return False
    with patch.object(typed_time, "last_any", return_value=int(now * 1000) - 299_000):
        return 2 not in login_clock.due(now)


def _unreadable(collect: Callable[[], holders.Snapshot]) -> bool:
    with (
        patch.object(holders, "_local", return_value=({}, {})),
        patch.object(holders.swarm_store, "connect", side_effect=OSError("stand in unreadable fleet")),
    ):
        return set(collect().protected) == {1, 2}


def _guards(now: float, folder: str, observed: list[holders.Snapshot], collect: Callable[[], holders.Snapshot]) -> bool:
    return _occupied(now, observed) and _clearance(now) and _proof(now, folder, observed) and _unreadable(collect)


check = guarded
