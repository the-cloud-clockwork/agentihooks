from typing import Any

import pytest

from hooks.connectors import contract
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit


@pytest.mark.feature("connector-contract")
@pytest.mark.parametrize("missing", ["compact", "refresh"])
def test_missing_method_is_a_finding(missing: str) -> None:
    fake = Fake()
    setattr(fake, missing, None)
    assert any(missing in finding for finding in contract.faults("fake", fake))


@pytest.mark.feature("connector-contract")
def test_wrong_arity_is_a_finding() -> None:
    fake = Fake()

    def wrong(_event: Any, _extra: Any) -> None:
        return None

    setattr(fake, "compact", wrong)
    assert any("compact" in finding for finding in contract.faults("fake", fake))


@pytest.mark.feature("connector-contract")
def test_conforming_fake_has_no_findings() -> None:
    assert contract.faults("fake", Fake()) == []
