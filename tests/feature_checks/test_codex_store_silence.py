from collections.abc import Callable
from typing import Any

import pytest

from scripts.inbox import codex
from scripts.inbox.receipts import DispatchError
from scripts.storage.errors import StoreSilent
from scripts.swarm import fresh_proof

CHECK = "codex-pump-outlives-store-silence"


@pytest.mark.feature("codex-store-silence-session-check")
def test_the_store_silence_check_is_registered_and_passes() -> None:
    from scripts.feature_checks.registered import codex_pump_outlives_store_silence

    assert fresh_proof.CHECKS[CHECK] is codex_pump_outlives_store_silence.check
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.parametrize("broken", ["expired", "successor", "retired"])
@pytest.mark.feature("codex-store-silence-session-check")
def test_the_check_refuses_removed_lease_recovery_or_execution_fences(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    check = fresh_proof.CHECKS[CHECK]
    assert check() is True

    def renew(pump: codex.Pump) -> None:
        binding = pump.binding
        if broken == "expired":
            raise DispatchError("expired lease no longer delivers")
        if broken != "retired":
            binding.transport.require()
        if broken != "successor" and pump.dispatcher.owner(binding.recipient):
            raise DispatchError("successor owns the inbox")
        pump.dispatcher.own(binding.recipient, binding.owner, ttl_s=60)

    monkeypatch.setattr(codex.Pump, "_renew", renew)
    assert check() is False


@pytest.mark.parametrize("broken", ["publication", "output", "exit"])
@pytest.mark.feature("codex-store-silence-session-check")
def test_the_check_refuses_fatal_publication_or_lost_child_output_and_exit(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    from scripts.hive import launch_logs

    check = fresh_proof.CHECKS[CHECK]
    assert check() is True
    original: Callable[..., int] = launch_logs.main

    def launch(*args: Any, **kwargs: Any) -> int:
        if broken == "publication":
            raise StoreSilent("optional log publication failed")
        result = original(*args, **kwargs)
        return 0 if broken == "exit" else result

    if broken == "output":
        monkeypatch.setattr(launch_logs, "redacted_lines", lambda lines: iter(["still running\n"]))
    else:
        monkeypatch.setattr(launch_logs, "main", launch)
    assert check() is False
