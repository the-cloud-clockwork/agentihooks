from collections.abc import Callable
from importlib import import_module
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
    from scripts.feature_checks import turn_end_lines
    from scripts.feature_checks.registered import turn_end_appended_lines

    check = fresh_proof.CHECKS["turn-end-appended-lines"]
    assert check is turn_end_appended_lines.check is turn_end_lines.holds
    assert check()
    module_name, name, position = {
        "brain_writer": ("hooks.context.brain_writer_hook", "write_markers", 1),
        "auto_save": ("hooks.memory.auto_save", "auto_save_session", 1),
        "notify_on_error": ("hooks.hook_manager", "notify_on_error", 0),
    }[job]
    module = import_module(module_name)
    original: Callable[..., Any] = getattr(module, name)

    def regressed(*args: Any, **kwargs: Any) -> Any:
        if broken == "no_output":
            return None
        Path(args[position]).read_bytes()
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, regressed)
    assert not check()
