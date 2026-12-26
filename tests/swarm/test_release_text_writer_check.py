"""The fresh session check of the release message's writer answers no once the ledger refuses too little or too much."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import release_text_writer
from scripts.swarm import delivery_scope, fresh_proof

pytestmark = pytest.mark.unit


def none_refused(by: str, fields: dict[str, Any]) -> None:
    return None


def all_refused(by: str, fields: dict[str, Any]) -> None:
    raise ValueError(f"{by} cannot set pending_release")


def slaves_refused(by: str, fields: dict[str, Any]) -> None:
    if by != "swarm" and not by.startswith("master@"):
        raise ValueError(f"{by} cannot set pending_release")


def refused_without_the_field(by: str, fields: dict[str, Any]) -> None:
    if by != "swarm" and not by.startswith(("master@", "slave@")):
        raise ValueError(f"{by} cannot set this")


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_the_registered_check_passes_on_the_installed_ledger() -> None:
    assert fresh_proof.CHECKS["release-text-writer"] is release_text_writer.kept
    assert release_text_writer.kept() is True


@pytest.mark.feature("deliver-pending-scope-on-settle")
@pytest.mark.parametrize("rule", [none_refused, all_refused, slaves_refused, refused_without_the_field])
def test_the_check_fails_once_the_rule_is_broken(rule: Callable[[str, dict[str, Any]], None]) -> None:
    with patch.object(delivery_scope, "check_release_writer", rule):
        assert release_text_writer.kept() is False
