from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts.codex_session import protocol
from scripts.hive import launch_logs
from scripts.inbox import codex
from scripts.inbox.receipts import DispatchError
from scripts.storage.errors import StoreError, StoreSilent
from scripts.swarm import naming


def lease_recovers() -> bool:
    recipient = naming.build("engineer", "abc123", 1)
    transport = Mock(spec=codex.Transport)
    binding = codex.Binding(Mock(spec=protocol.Connection), "thread", recipient, "probe", transport)
    pump = cast(Any, codex.Pump(Mock(), binding))
    held = [""]

    def owner(_recipient: str) -> str:
        return held[0]

    def own(_recipient: str, owner: str, **_options: object) -> None:
        held[0] = owner

    with (
        patch.object(pump.dispatcher, "renew", return_value=False),
        patch.object(pump.dispatcher, "owner", side_effect=owner),
        patch.object(pump.dispatcher, "own", side_effect=own) as claim,
    ):
        try:
            pump._renew()
        except DispatchError:
            return False
        if held != ["probe"] or transport.require.call_count != 1 or claim.call_count != 1:
            return False
        held[0] = "successor"
        try:
            pump._renew()
        except DispatchError:
            if held != ["successor"] or claim.call_count != 1:
                return False
        else:
            return False
        held[0] = ""
        transport.require.side_effect = codex.StaleExecution("execution is no longer current")
        try:
            pump._renew()
        except codex.StaleExecution:
            return not held[0] and claim.call_count == 1
        return False


def launch_continues(failed_write: int) -> bool:
    store = Mock()
    store.execution_registry.get.return_value = SimpleNamespace(execution_id="execution", generation=1, hive="hive")
    retained: list[str] = []

    def publish(_key: str, _field: str, value: str) -> None:
        if store.redis.hset.call_count - 1 == failed_write:
            raise StoreSilent("store silent across a workstation freeze")
        retained.append(value)

    store.redis.hset.side_effect = publish
    process = SimpleNamespace(stdout=iter(["still running\n", "recovered\n"]), wait=lambda: 9)
    output, errors = StringIO(), StringIO()
    with (
        patch.object(launch_logs, "connect", return_value=store),
        patch.object(launch_logs.subprocess, "Popen", return_value=nullcontext(process)),
        redirect_stdout(output),
        redirect_stderr(errors),
    ):
        try:
            result = launch_logs.main(["--slug", "fixture", "--execution", "execution", "--", "server"])
        except StoreError:
            return False
    expected = "still running\nrecovered\n"
    return (
        result == 9
        and output.getvalue() == expected
        and bool(retained)
        and retained[-1] == expected
        and store.redis.hset.call_count == 3
        and "publication skipped" in errors.getvalue()
    )


def outlives() -> bool:
    return lease_recovers() and launch_continues(0) and launch_continues(1)


check = outlives
