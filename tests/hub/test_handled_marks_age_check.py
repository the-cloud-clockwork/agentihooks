from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from scripts.events import nats


@pytest.mark.feature("handled-marks-age")
def test_registered_fresh_check_refuses_no_update_and_a_bypassed_guard() -> None:
    from scripts.feature_checks import handled_marks_age
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["handled-marks-age"] is handled_marks_age.reconciled
    assert handled_marks_age.reconciled()
    with patch.object(nats, "reconcile_marks_age", AsyncMock(return_value={})):
        assert not handled_marks_age.reconciled()

    original = nats.reconcile_marks_age

    async def unsafe(js: Any, age: float | None) -> dict[str, str]:
        js.configs[next(name for name in js.configs if name != "KV_hub-versions")].max_age = 1.0
        return await original(js, age)

    with patch.object(nats, "reconcile_marks_age", unsafe):
        assert not handled_marks_age.reconciled()
