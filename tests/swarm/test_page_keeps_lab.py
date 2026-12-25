"""The fresh session check of the page's lab part answers no once an estimate goes out without the stored lab reading."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import page_keeps_lab
from scripts.swarm import fresh_proof, time_left

pytestmark = pytest.mark.unit


def bare(writer: Callable[..., object], slug: str, inputs: dict[str, Any]) -> None:
    writer(slug, inputs["slots"], inputs["ci_minutes"])


def unread(store: Any, slug: str) -> dict[str, Any]:
    return {}


@pytest.mark.feature("ledger-stats-lab")
@pytest.mark.parametrize(("name", "broken"), [("write", bare), ("lab", unread)])
def test_the_lab_check_fails_once_an_estimate_loses_the_lab_reading(name: str, broken: Callable[..., Any]) -> None:
    assert fresh_proof.CHECKS["page-keeps-lab"] is page_keeps_lab.kept
    assert page_keeps_lab.kept() is True
    with patch.object(time_left, name, broken):
        assert page_keeps_lab.kept() is False
