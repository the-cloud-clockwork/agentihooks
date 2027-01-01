from collections.abc import Callable
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest


def play(monkeypatch: pytest.MonkeyPatch, module: ModuleType, **readings: Callable[..., Any]) -> None:
    monkeypatch.setattr(module, "time", SimpleNamespace(**{**vars(vars(module)["time"]), **readings}))
