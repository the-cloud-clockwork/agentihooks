import inspect
import textwrap
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive.lanes import HiveCount
from scripts.hub.admission import Admission
from tests.hive.test_expert_account_room import (
    test_legacy_expert_marks_are_cleared_without_refusing_workers as hive_regression,
)
from tests.hive.test_hive_cap import hives as hives
from tests.hub import test_admission
from tests.hub.test_expert_room import (
    test_a_worker_gets_the_last_measured_hive_room_while_an_expert_waits as hub_regression,
)
from tests.swarm.test_events_placement import rig as rig

hub_rig = test_admission.rig


def _change_refusal(monkeypatch: pytest.MonkeyPatch, owner: type[Any], name: str) -> None:
    original = getattr(owner, name)
    source = textwrap.dedent(inspect.getsource(original))
    assert "agents on the hive" in source
    namespace = dict(original.__globals__)
    exec(
        compile(source.replace("agents on the hive", "changed refusal words"), "<refusal-word-mutation>", "exec"),
        namespace,
    )
    monkeypatch.setattr(owner, name, namespace[name])


@pytest.mark.parametrize("cap", ["48", "auto"])
def test_hub_regression_rejects_changed_refusal_words(
    hub_rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cap: str
) -> None:
    _change_refusal(monkeypatch, Admission, "_full")
    hub_regression(hub_rig, monkeypatch, capsys, cap)


def test_hive_regression_rejects_changed_refusal_words(
    hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _change_refusal(monkeypatch, HiveCount, "left")
    hive_regression(hives, capsys)
