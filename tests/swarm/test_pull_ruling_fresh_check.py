from typing import Any

import pytest

from scripts.gates import intent
from scripts.swarm import fresh_proof


@pytest.mark.parametrize("broken", ["cache", "context", "refusal"])
@pytest.mark.feature("intent-check-pull-scope-ruling")
def test_the_fresh_pull_ruling_check_detects_a_stale_or_blind_judgment(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    check = fresh_proof.CHECKS["pull-scope-ruling-verdict"]
    assert check() is True
    if broken == "cache":
        monkeypatch.setattr(intent, "_ruling_moved", lambda *args: False)
    elif broken == "context":
        state_of = intent.state_of

        def without_ruling(*args: Any, **kwargs: Any) -> dict[str, Any]:
            state = state_of(*args, **kwargs)
            state.pop("scope_rulings", None)
            return state

        monkeypatch.setattr(intent, "state_of", without_ruling)
    else:
        judged = intent.judged

        def cleared(state: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            result = judged(state, **kwargs)
            return {**result, "verdict": "pass"} if state.get("scope_rulings") else result

        monkeypatch.setattr(intent, "judged", cleared)
    assert check() is False
