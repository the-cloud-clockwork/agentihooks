from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import fresh_proof


@pytest.mark.feature("turn-end-incremental-transcripts")
@pytest.mark.parametrize("job", ["brain_writer", "notify_on_error", "auto_save"])
@pytest.mark.parametrize("broken", ["reread", "no_output"])
def test_fresh_check_rejects_repeated_history_and_missing_outputs(
    monkeypatch: pytest.MonkeyPatch, job: str, broken: str
) -> None:
    assert "turn-end-appended-lines" in fresh_proof.CHECKS
    from scripts.feature_checks.registered import turn_end_appended_lines

    check = fresh_proof.CHECKS["turn-end-appended-lines"]
    assert check is turn_end_appended_lines.check
    assert check()
    if job == "brain_writer":
        from hooks.context import brain_writer_hook as module

        name, position = "write_markers", 1
    elif job == "auto_save":
        from hooks.memory import auto_save as module

        name, position = "auto_save_session", 1
    else:
        from hooks import hook_manager as module

        name, position = "notify_on_error", 0
    original: Callable[..., Any] = getattr(module, name)

    def regressed(*args: Any, **kwargs: Any) -> Any:
        if broken == "no_output":
            return None
        Path(args[position]).read_bytes()
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, regressed)
    assert not check()
