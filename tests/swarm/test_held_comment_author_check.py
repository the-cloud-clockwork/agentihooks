"""The fresh session check of a held comment's author answers no once the ledger signs too little or too much."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import held_comment_author
from scripts.swarm import delivery_scope, fresh_proof

pytestmark = pytest.mark.unit


def as_sent(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    return fields


def always_signed(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    signed = {key: {"by": by, "text": entry["text"]} for key, entry in fields.get("pending_comments", {}).items()}
    return {**fields, "pending_comments": signed}


def marks_kept(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    held, sent = task.get("pending_comments", {}), fields.get("pending_comments", {})
    signed = {key: entry if held.get(key) == entry else {**entry, "by": by} for key, entry in sent.items()}
    return {**fields, "pending_comments": signed}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_the_registered_check_passes_on_the_installed_ledger() -> None:
    assert fresh_proof.CHECKS["held-comment-author"] is held_comment_author.signed
    assert held_comment_author.signed() is True


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("rule", [as_sent, always_signed, marks_kept])
def test_the_check_fails_once_the_author_rule_is_broken(rule: Callable[..., dict[str, Any]]) -> None:
    with patch.object(delivery_scope, "signed_comments", rule):
        assert held_comment_author.signed() is False
