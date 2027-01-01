"""The old names of the brain settings on ``hooks.config``: nothing of ours reads one, and one that is set still counts."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import config
from hooks.connectors import brain, host, lifecycle
from hooks.observability import consultation
from scripts.feature_checks import old_brain_names
from scripts.swarm import fresh_proof
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake
from tests.feature_checks.test_landed_fix_checks import changed

pytestmark = pytest.mark.unit

MESSAGE = "<!-- @lesson -->lesson of the turn<!-- @/lesson -->"
DEPRECATION = "BRAIN settings compatibility is deprecated; use the connector settings reader"


class Telling(Fake):
    """A brain connector that tells its settings."""

    def __init__(self, told: Mapping[str, Any]) -> None:
        super().__init__()
        self.told = told

    def settings(self) -> Mapping[str, Any]:
        return self.told


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> Mock:
    log = Mock()
    monkeypatch.setattr("hooks.common.log", log)
    monkeypatch.setattr(config, "_BRAIN_COMPAT_WARNED", False)
    return log


@pytest.fixture
def outbox(home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    def at_once(job: Callable[..., Any], *args: Any, timeout_sec: int, task_name: str) -> None:
        job(*args)

    folder = tmp_path / "told"
    speaker = Telling({"BRAIN_ENABLED": True, "BRAIN_WRITER_ENABLED": True, "BRAIN_WRITER_OUTBOX": str(folder)})
    install(brain=speaker, agentibrain=speaker)
    home({"brain": {}})
    monkeypatch.setattr("hooks._async.fork_and_call", at_once)
    return folder


def _told(logged: Mock) -> int:
    return [call.args for call in logged.call_args_list].count((DEPRECATION,))


def _kept(folder: Path) -> int:
    return len(list(folder.rglob("*.json")))


@pytest.mark.feature("old-brain-names-only-translated")
def test_a_stop_with_no_old_name_set_keeps_its_markers_and_logs_no_deprecation(outbox: Path, logged: Mock) -> None:
    lifecycle.stop("one", "/w", "", MESSAGE)
    assert _kept(outbox) == 1
    assert _told(logged) == 0


@pytest.mark.feature("old-brain-names-only-translated")
def test_a_stop_with_an_old_name_set_uses_its_value_and_logs_the_deprecation_once(
    outbox: Path, logged: Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(vars(config), "BRAIN_WRITER_OUTBOX", str(tmp_path / "set"))
    lifecycle.stop("one", "/w", "", MESSAGE)
    assert (_kept(outbox), _kept(tmp_path / "set")) == (0, 1)
    assert _told(logged) == 1


@pytest.mark.feature("old-brain-names-only-translated")
@pytest.mark.parametrize("told", [True, False], ids=["told", "no settings"])
def test_an_old_name_outweighs_a_connector_whether_or_not_it_tells(
    told: bool, install: Install, logged: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(agentibrain=Telling({"BRAIN_URL": "http://told"}) if told else Fake())
    monkeypatch.setitem(vars(config), "BRAIN_URL", "http://set")
    assert host.connector_settings()["BRAIN_URL"] == "http://set"
    assert config.BRAIN_URL == "http://set"
    assert config.BRAIN_CHANNEL == "brain"
    assert _told(logged) == 1


@pytest.mark.feature("old-brain-names-only-translated")
def test_the_feed_age_and_the_consultation_record_read_no_old_name(
    outbox: Path, logged: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivery = Mock()
    monkeypatch.setattr(consultation, "_delivery", delivery)
    brain.feed_file()
    consultation._connector("one", None, "refresh")
    delivery.assert_called_once_with("one", None, "missing", "refresh")
    assert _told(logged) == 0


@pytest.mark.feature("old-brain-names-only-translated")
@pytest.mark.parametrize("fault", ["none", "a reader asks by the old name", "a set value is left out"])
def test_the_registered_check_holds_and_fails_on_each_planted_fault(
    fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if fault == "a reader asks by the old name":
        asked = 'connector_settings()["BRAIN_WRITER_ENABLED"]'
        changed(monkeypatch, brain, "ending", asked, "config.BRAIN_WRITER_ENABLED")
    elif fault == "a set value is left out":
        changed(monkeypatch, host, "connector_settings", ", **config.set_by_old_names()", "")
    assert old_brain_names.told_once() is (fault == "none")
    assert fresh_proof._observe("old-brain-names-told-once") is (fault == "none")
