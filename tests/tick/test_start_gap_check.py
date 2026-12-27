from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import start_gap_not_suspect
from scripts.swarm import fresh_proof, tick

pytestmark = pytest.mark.unit


def _always(slug: str, store: Any, ledger: Any, runtime: Any, rows: Any, agent: Any, now_ms: int) -> list[str]:
    store.put_agent(slug, replace(agent, state=tick.SUSPECT))
    return []


def _never(*given: Any) -> list[str]:
    return []


@pytest.mark.feature("hub-pending-admission-preserves-codex-launch")
def test_the_registered_check_fails_once_every_or_no_unanswered_start_is_marked() -> None:
    check = fresh_proof.CHECKS["start-gap-not-suspect"]
    assert check is start_gap_not_suspect.spared
    assert check()
    for watch in (_always, _never):
        with patch.object(tick, "_watch_remote", watch):
            assert not check()
