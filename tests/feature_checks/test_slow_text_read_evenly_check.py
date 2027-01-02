"""The fresh session check that a long hostile line is read in time that grows evenly."""

import re

import pytest

from hooks.context import kubectl_mutation_guard as guard
from hooks.filters.finders import string_literals
from scripts.feature_checks import slow_text_read_evenly
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.wall_clock]

SLOW_HELM = re.compile(r"\bhelm\s+(?:[^\n;|&]*?\s)?(?:install|upgrade|rollback)\b", re.IGNORECASE)
SLOW_PLACEHOLDER = re.compile(r"\{[^}]*\}\}")


@pytest.mark.feature("deploy-guard-reads-heredoc-text")
def test_the_check_passes_on_the_code_a_session_runs() -> None:
    assert fresh_proof.CHECKS["slow-text-read-evenly"] is slow_text_read_evenly.long_lines_read_evenly
    assert slow_text_read_evenly.long_lines_read_evenly() is True


@pytest.mark.feature("deploy-guard-reads-heredoc-text")
def test_the_check_fails_on_the_old_helm_expression(monkeypatch: pytest.MonkeyPatch) -> None:
    def old(command: str) -> bool:
        return SLOW_HELM.search(command) is not None

    monkeypatch.setattr(guard, "_unparsed_helm_deploys", old)
    assert slow_text_read_evenly.long_lines_read_evenly() is False


@pytest.mark.feature("page-text-filter-wordless-literals")
def test_the_check_fails_on_a_slow_placeholder_expression(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(text: str) -> str:
        return SLOW_PLACEHOLDER.sub(" ", text)

    monkeypatch.setattr(string_literals, "_without_placeholders", slow)
    assert slow_text_read_evenly.long_lines_read_evenly() is False
