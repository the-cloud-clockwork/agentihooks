"""The fresh session check that an expert starts on Fable or is refused by name."""

from typing import Any

import pytest

from scripts import claude_quota_balancer as quota
from scripts.feature_checks import expert_on_fable
from scripts.routing import model_route
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("expert-runs-on-fable")
@pytest.mark.parametrize("fault", ["", "never read again", "never refused", "after the prompt", "untold"])
def test_the_fable_check_fails_on_each_way_an_expert_lost_its_model(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def refuses(*_: Any, **__: Any) -> Any:
        raise quota.RoutingError("no account")

    faults: dict[str, tuple[Any, str, Any]] = {
        "never read again": (model_route, "fable_account", refuses),
        "never refused": (model_route, "fable_account", lambda decision, *_, **__: decision),
        "after the prompt": (quota, "model_launch_args", lambda args, *_: [*args[2:], "--model", "opus"]),
        "untold": (model_route, "settled", lambda args, *_: (["--model", "opus", *args[2:]], {})),
    }
    if fault:
        monkeypatch.setattr(*faults[fault])
    assert expert_on_fable.held() is not bool(fault)
    assert fresh_proof._observe("expert-runs-on-fable") is not bool(fault)  # pyright: ignore[reportPrivateUsage]
