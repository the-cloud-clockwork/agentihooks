from typing import Any

import pytest

from scripts import ci_wiring, gate_protected
from tests.gate_workflow_forms import candidate_grader
from tests.test_gate_protected_lab_refresh import _forms

pytestmark = pytest.mark.unit


def _constrained_forms() -> tuple[dict[str, Any], dict[str, Any], ci_wiring.Wiring, dict[str, Any]]:
    base, head, config, actors = _forms()
    head["test.yml"]["jobs"]["gate-required"]["steps"][:-1] = candidate_grader()._lab_refresh_steps()
    return base, head, config, actors


@pytest.mark.feature("protected-constrained-refresh-activation")
def test_native_grader_accepts_the_announced_constrained_prefix_and_legacy() -> None:
    base, head, config, actors = _constrained_forms()
    for before, after in ((base, head), (head, base), (head, head), (base, base)):
        assert gate_protected.grade(before, config, after, config, actors) == []


@pytest.mark.feature("protected-constrained-refresh-activation")
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run", "python -m pip install --quiet PyYAML==6.0.3 jsonschema==4.25.1"),
        ("run", "python -m pip install --quiet PyYAML jsonschema"),
        ("run", "python -m pip install --quiet --constraint other.lock PyYAML jsonschema"),
        ("run", "python -m pip install --quiet --constraint .github/test-requirements.lock PyYAML jsonschema extra"),
        ("working-directory", "${{ github.workspace }}"),
        ("name", "Install an unannounced refresh"),
    ],
)
def test_native_grader_refuses_unannounced_refresh_prefixes(field: str, value: str) -> None:
    base, head, config, actors = _constrained_forms()
    head["test.yml"]["jobs"]["gate-required"]["steps"][2][field] = value
    assert gate_protected.grade(base, config, head, config, actors)


@pytest.mark.feature("protected-constrained-refresh-activation")
def test_native_refresh_renderer_matches_the_announced_candidate() -> None:
    assert gate_protected._lab_refresh_steps() == candidate_grader()._lab_refresh_steps()
