from unittest.mock import patch

import pytest

from scripts import ci_prepush, feature_map
from scripts.feature_checks import prepush_released_map
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-released-feature-map")
def test_the_check_fails_once_the_released_map_is_not_compared_or_every_map_is_refused() -> None:
    assert prepush_released_map.compares()
    with patch.object(ci_prepush, "_release", return_value=""):
        assert prepush_released_map.verdict(prepush_released_map.HELD + "\n") == "no step"
        assert not prepush_released_map.compares()
    with patch.object(feature_map, "_serialization_churn"):
        assert not prepush_released_map.compares()
    with patch.object(feature_map, "check_released", side_effect=ValueError("refused")):
        assert not prepush_released_map.compares()


@pytest.mark.feature("prepush-released-feature-map")
@pytest.mark.parametrize("compared", [True, False])
def test_the_registered_map_entries_check_answers_with_the_comparison(compared: bool) -> None:
    with patch.object(prepush_released_map, "compares", return_value=compared):
        assert fresh_proof.CHECKS["prepush-map-entries"]() is compared
