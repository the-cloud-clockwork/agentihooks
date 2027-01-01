from types import SimpleNamespace
from unittest import mock

import pytest

from scripts.swarm_v2 import supervision_processes as trees
from scripts.swarm_v2 import supervision_runtime
from scripts.swarm_v2 import supervision_runtime as runtime
from tests import own_clock


def replaces_the_clock_of_every_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    # ruleid: supervision-clock-replaced-process-wide
    monkeypatch.setattr(runtime.time, "monotonic", mock.Mock(side_effect=[0, 0, 2]))
    # ruleid: supervision-clock-replaced-process-wide
    monkeypatch.setattr(supervision_runtime.time, "monotonic", lambda: 0)
    # ruleid: supervision-clock-replaced-process-wide
    monkeypatch.setattr(runtime.trees.time, "sleep", lambda seconds: None)
    # ruleid: supervision-clock-replaced-process-wide
    monkeypatch.setattr(trees.time, "sleep", lambda seconds: None)
    # ruleid: supervision-clock-replaced-process-wide
    monkeypatch.setattr("scripts.swarm_v2.supervision_runtime.time.monotonic", lambda: 0)
    # ruleid: supervision-clock-replaced-process-wide
    setattr(runtime.time, "monotonic", lambda: 0)
    # ruleid: supervision-clock-replaced-process-wide
    runtime.time.monotonic = lambda: 0
    # ruleid: supervision-clock-replaced-process-wide
    with mock.patch.object(runtime.time, "monotonic", return_value=0):
        pass
    # ruleid: supervision-clock-replaced-process-wide
    with mock.patch("scripts.swarm_v2.supervision_processes.time.monotonic", return_value=0):
        pass


def plays_the_clock_in_the_module_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # ok: supervision-clock-replaced-process-wide
    own_clock.play(monkeypatch, runtime, monotonic=mock.Mock(side_effect=[0, 0, 2]))
    # ok: supervision-clock-replaced-process-wide
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: 0))
    # ok: supervision-clock-replaced-process-wide
    monkeypatch.setattr("scripts.swarm_v2.supervision_runtime.time", SimpleNamespace(monotonic=lambda: 0))
    # ok: supervision-clock-replaced-process-wide
    started = runtime.time.monotonic()
    assert started is not None


def replaces_something_else(monkeypatch: pytest.MonkeyPatch) -> None:
    # ok: supervision-clock-replaced-process-wide
    monkeypatch.setattr(runtime.subprocess, "run", lambda *args, **kwargs: None)
