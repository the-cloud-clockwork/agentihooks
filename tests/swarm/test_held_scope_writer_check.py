"""The fresh session check of a held scope piece's writer answers no once a piece is signed or delivered wrongly."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import held_scope_writer
from scripts.swarm import delivery_scope, fresh_proof
from scripts.tick.steps import pending_scope

pytestmark = pytest.mark.unit


def as_sent(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    return fields


def always_signed(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    pieces = [{"by": by, "text": delivery_scope.piece_text(piece)} for piece in fields.get("pending_scope", [])]
    return {**fields, "pending_scope": pieces}


def without_a_name(piece: delivery_scope.Piece) -> str:
    return f"- {delivery_scope.piece_text(piece)}"


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_the_registered_check_passes_on_the_installed_code() -> None:
    assert fresh_proof.CHECKS["held-scope-writer"] is held_scope_writer.named
    assert held_scope_writer.named() is True


@pytest.mark.feature("deliver-pending-scope-on-settle")
@pytest.mark.parametrize("rule", [as_sent, always_signed])
def test_the_check_fails_once_a_piece_is_signed_wrongly(rule: Callable[..., dict[str, Any]]) -> None:
    with patch.object(delivery_scope, "signed_scope", rule):
        assert held_scope_writer.named() is False


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_the_check_fails_once_the_message_names_nobody() -> None:
    with patch.object(pending_scope, "_piece_line", without_a_name):
        assert held_scope_writer.named() is False
