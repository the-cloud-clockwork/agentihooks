from collections.abc import Callable
from unittest.mock import patch

import pytest

from hooks.classifier import down_cache, settings
from hooks.classifier.errors import BackendFailure
from scripts.feature_checks import refused_model_leaves_gateway
from scripts.swarm import fresh_proof


@pytest.mark.feature("refused-model-leaves-gateway-up")
def test_the_registered_check_holds() -> None:
    assert fresh_proof.CHECKS["refused-model-leaves-gateway"] is refused_model_leaves_gateway.holds
    assert refused_model_leaves_gateway.holds() is True


def _mark_on_every_failure(init: Callable[..., None]) -> Callable[..., None]:
    def marking(self: BackendFailure, *args: object, **options: object) -> None:
        init(self, *args, **options)
        down_cache.mark_down()

    return marking


@pytest.mark.feature("refused-model-leaves-gateway-up")
def test_the_check_refuses_a_mark_set_by_one_refusal() -> None:
    with patch.object(BackendFailure, "__init__", _mark_on_every_failure(BackendFailure.__init__)):
        assert refused_model_leaves_gateway.holds() is False


@pytest.mark.feature("refused-model-leaves-gateway-up")
def test_the_check_refuses_a_gateway_that_is_never_marked() -> None:
    with patch.object(down_cache, "mark_down"):
        assert refused_model_leaves_gateway.holds() is False


@pytest.mark.feature("refused-model-leaves-gateway-up")
def test_the_check_refuses_a_default_model_the_gateway_dropped() -> None:
    with patch.object(settings, "DEFAULT_MODELS", (*settings.DEFAULT_MODELS, "dropped-model")):
        assert refused_model_leaves_gateway.holds() is False
