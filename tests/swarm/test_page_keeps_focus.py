"""The fresh session check of the page's focus answers no once an estimate loses it or never lets it go."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import page_keeps_focus
from scripts.swarm import freeze, fresh_proof, time_left

pytestmark = pytest.mark.unit


def emptied(writer: Callable[..., object], slug: str, inputs: dict[str, Any]) -> None:
    writer(slug, inputs["slots"], inputs["ci_minutes"], fix_phase=inputs.get("fix_phase", ""), watched=[])


def unnamed(config: Any, doc: dict[str, Any]) -> dict[str, Any]:
    return {"watched": doc[freeze.WATCHED]} if doc.get(freeze.WATCHED) else {}


@pytest.mark.feature("swarm-page-keeps-focus-between-estimates")
@pytest.mark.parametrize(("name", "broken"), [("write", emptied), ("focus", unnamed)])
def test_the_focus_check_fails_once_an_estimate_loses_or_never_clears_it(name: str, broken: Callable[..., Any]) -> None:
    assert fresh_proof.CHECKS["page-keeps-focus"] is page_keeps_focus.kept
    assert page_keeps_focus.kept() is True
    with patch.object(time_left, name, broken):
        assert page_keeps_focus.kept() is False
