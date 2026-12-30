import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
WITHOUT_NATS = "import sys; sys.modules['nats'] = None; "
BUCKETS = "AGENTIHOOKS_STATE_BUS_BUCKETS"
CLASSES = (
    "from scripts.events import state; from scripts.events.bus import StateConflict; "
    "assert state._unavailable('bus') == (ModuleNotFoundError, OSError, RuntimeError, StateConflict); "
    "assert state._unanswered('bus') == (ModuleNotFoundError, OSError); "
    "assert state._refused('bus') == (); "
    "assert ModuleNotFoundError in state.unavailable(); "
    "assert ModuleNotFoundError in state.unanswered(); "
    "assert ModuleNotFoundError not in state.refused()"
)
COUNTS = (
    "from hooks.context import account_sessions; "
    "assert account_sessions.hive_held('claude') == {}; "
    "assert isinstance(account_sessions.sessions_by_account(), dict)"
)
WORDS = (
    "from hooks.context import operator_words; "
    "assert operator_words._writes_shared() is False; "
    "assert operator_words.record('master@probe', 'ship it', swarm='probe') is True"
)
CHANNEL = (
    "from types import SimpleNamespace; import scripts.inbox.channel; from scripts.inbox import look; "
    "assert look.look_for(SimpleNamespace(redis=None), 'master@probe') is None"
)
FOLLOWER = (
    "from scripts.hive import both_stores; from scripts.events.bus import StateConflict, StateRefused; "
    "assert both_stores.failures() == "
    "(ModuleNotFoundError, OSError, RuntimeError, ValueError, StateConflict, StateRefused)"
)


def without_nats(code: str, **settings: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", WITHOUT_NATS + code],
        cwd=ROOT,
        env={**os.environ, **settings},
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.feature("store-errors-without-nats")
def test_the_store_errors_are_named_without_nats_installed() -> None:
    result = without_nats(CLASSES, **{BUCKETS: "hives"})
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.mark.feature("store-errors-without-nats")
def test_the_launch_counts_sessions_without_nats_installed() -> None:
    result = without_nats(COUNTS, **{BUCKETS: "hives"})
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.mark.feature("store-errors-without-nats")
def test_a_hook_keeps_operator_words_without_nats_installed(tmp_path: Path) -> None:
    result = without_nats(WORDS, **{BUCKETS: "operator-words", "AGENTIHOOKS_HOME": str(tmp_path)})
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.mark.feature("store-errors-without-nats")
def test_the_inbox_channel_loads_without_nats_installed() -> None:
    result = without_nats(CHANNEL)
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.mark.feature("store-errors-without-nats")
def test_the_following_store_errors_are_named_without_nats_installed() -> None:
    result = without_nats(FOLLOWER)
    assert result.returncode == 0, result.stderr[-2000:]
