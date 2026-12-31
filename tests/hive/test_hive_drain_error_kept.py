"""The fresh session check of the kept drain error passes on the installed command and fails once the error is gone."""

import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import hive_drain_error_kept
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

ERROR = "no store here"
TRACE = 'Traceback (most recent call last):\n  File "cli.py", line 1, in _drain\n    raise it\n'


def _kept(at: datetime, hive: str = "drain-check", pod: str = "", trace: str = TRACE, error: str = ERROR) -> str:
    told = f"the drain of hive {hive} on pod {pod or socket.gethostname()} failed"
    return f"{at.isoformat(timespec='seconds')} {told}\n{trace}auth.HiveError: {error}\n"


def _drain(
    monkeypatch: pytest.MonkeyPatch, text: str, code: int = 1, said: str = f"hive drain refused: {ERROR}\n"
) -> Any:
    """Puts a drain in place of the installed one that keeps text, ends with code and prints said."""
    given: dict[str, str] = {}

    def run(command: list[str], env: dict[str, str], **_: Any) -> subprocess.CompletedProcess[str]:
        given.update(env)
        if text:
            log = Path(env["AGENTIHOOKS_HOME"]) / "logs" / "hive-drain-failures.log"
            log.parent.mkdir()
            log.write_text(text)
        return subprocess.CompletedProcess(command, code, "", said)

    monkeypatch.setattr(hive_drain_error_kept.subprocess, "run", run)
    return given


@pytest.mark.feature("hive-drain-failure-kept")
def test_the_registered_drain_check_passes_on_the_command_as_it_is() -> None:
    assert fresh_proof.CHECKS["hive-drain-error-kept"] is hive_drain_error_kept.holds
    assert hive_drain_error_kept.holds() is True


@pytest.mark.feature("hive-drain-failure-kept")
def test_the_drain_check_hands_its_drain_a_refused_store_and_nothing_of_the_hive_it_runs_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", "of-the-real-hive")
    given = _drain(monkeypatch, _kept(datetime.now(UTC)))

    assert hive_drain_error_kept.holds() is True

    assert set(given) == {"HOME", "PATH", "AGENTIHOOKS_HOME", "AGENTIHOOKS_SWARM_STORE", *hive_drain_error_kept.NAMED}
    assert given["AGENTIHOOKS_SWARM_STORE"] == "refused"
    assert {given[name] for name in hive_drain_error_kept.NAMED} == {"drain-check"}
    assert not Path(given["AGENTIHOOKS_HOME"]).exists()


@pytest.mark.feature("hive-drain-failure-kept")
@pytest.mark.parametrize(
    "wrong",
    [
        {"hive": "another"},
        {"pod": "another-pod"},
        {"trace": ""},
        {"trace": TRACE.replace("in _drain", "in elsewhere")},
        {"error": "another error"},
    ],
)
def test_the_drain_check_fails_once_the_kept_error_misses_a_part(
    monkeypatch: pytest.MonkeyPatch, wrong: dict[str, str]
) -> None:
    _drain(monkeypatch, _kept(datetime.now(UTC), **wrong))
    assert hive_drain_error_kept.holds() is False


@pytest.mark.feature("hive-drain-failure-kept")
@pytest.mark.parametrize("off", [timedelta(minutes=-5), timedelta(minutes=5)])
def test_the_drain_check_fails_on_an_error_of_another_time(monkeypatch: pytest.MonkeyPatch, off: timedelta) -> None:
    _drain(monkeypatch, _kept(datetime.now(UTC) + off))
    assert hive_drain_error_kept.holds() is False


@pytest.mark.feature("hive-drain-failure-kept")
def test_the_drain_check_fails_once_nothing_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    _drain(monkeypatch, "")
    assert hive_drain_error_kept.holds() is False


@pytest.mark.feature("hive-drain-failure-kept")
@pytest.mark.parametrize(("code", "said"), [(0, f"hive drain refused: {ERROR}\n"), (1, "")])
def test_the_drain_check_fails_once_the_drain_ends_or_prints_otherwise(
    monkeypatch: pytest.MonkeyPatch, code: int, said: str
) -> None:
    _drain(monkeypatch, _kept(datetime.now(UTC)), code, said)
    assert hive_drain_error_kept.holds() is False
