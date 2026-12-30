import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import master_claude_login as login
from scripts import master_login_renewal as renewal
from scripts.routing import login_clock
from scripts.routing import login_clock_holders as holders
from scripts.routing import login_clock_state as state
from scripts.swarm import typed_time


def check() -> bool:
    now = 1_798_164_000.0
    ends = int((now + 7 * 86_400) * 1000)
    observed = [holders.Snapshot({}, {2: ("",)}, ())]
    collect = holders.snapshot
    with TemporaryDirectory() as folder, ExitStack() as stack:
        for target, name, value in (
            (login.hooks_config, "AGENTIHOOKS_HOME", folder),
            (login, "logins", lambda: {1: "first", 2: "second"}),
            (login, "refresh_expires", lambda number: ends),
            (login, "refused", lambda number: False),
            (login, "dead", lambda number: False),
            (login, "in_use", lambda number: number in observed[0].readers),
            (renewal, "last_try", lambda number: None),
            (typed_time, "last_any", lambda: None),
            (holders, "snapshot", lambda: observed[0]),
            (state, "refused_since", lambda number, at: False),
        ):
            stack.enter_context(patch.object(target, name, value))
        if 2 in login_clock.due(now):
            return False
        for reason in ("master on remote", "slave on local", "machine unreadable"):
            observed[0] = holders.Snapshot({1: reason, 2: reason}, {}, ())
            if login_clock.due(now + 8 * 86_400):
                return False
        observed[0] = holders.Snapshot({}, {1: ("",)}, ())
        if 1 not in login_clock.due(now):
            return False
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
        if state.blocked(1):
            return False
        transcript = Path(folder) / "reader.jsonl"
        transcript.touch()
        state.begin(1, [str(transcript)], now)
        state.completed(1, now + 1)
        if state.proven():
            return False
        transcript.write_text(
            json.dumps({"type": "assistant", "timestamp": "2026-12-25T02:00:02Z", "message": {"role": "assistant"}})
            + "\n"
        )
        if not state.proven():
            return False
        observed[0] = holders.Snapshot({}, {2: ("",)}, ())
        if 2 not in login_clock.due(now):
            return False
        with patch.object(typed_time, "last_any", return_value=int(now * 1000) - 299_000):
            if 2 in login_clock.due(now):
                return False
        with (
            patch.object(holders, "_local", return_value=({}, {})),
            patch.object(holders.swarm_store, "connect", side_effect=OSError("stand in unreadable fleet")),
        ):
            if set(collect().protected) != {1, 2}:
                return False
    return True
