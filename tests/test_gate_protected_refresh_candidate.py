import copy
import hashlib
import json
from typing import Any

import pytest

from scripts import ci_frozen, gate_protected
from tests.gate_workflow_forms import CANDIDATE, CURRENT_NEEDS, ROOT, candidate_grader, legacy_gate_steps
from tests.test_gate_protected_lab_refresh import _forms

pytestmark = pytest.mark.unit


@pytest.mark.feature("protected-constrained-refresh-candidate")
def test_the_constrained_refresh_candidate_is_announced_with_exact_bytes() -> None:
    registry = json.loads((ROOT / gate_protected.FROZEN).read_bytes())
    assert CANDIDATE in registry["scripts/gate_protected.py"]
    content = (ROOT / ci_frozen.CANDIDATES / CANDIDATE).read_bytes()
    assert (
        hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content, usedforsecurity=False).hexdigest()
        == CANDIDATE
    )


@pytest.mark.feature("protected-constrained-refresh-candidate")
def test_the_candidate_accepts_the_locked_refresh_and_legacy_aggregation() -> None:
    base, head, config, actors = _forms()
    steps = head["test.yml"]["jobs"]["gate-required"]["steps"]
    steps[:-1] = candidate_grader()._lab_refresh_steps()
    install = steps[2]
    assert install["working-directory"] == "${{ github.workspace }}/grader"
    assert (
        install["run"] == "python -m pip install --quiet --constraint .github/test-requirements.lock PyYAML jsonschema"
    )
    for before, after in ((base, head), (head, base), (head, head), (base, base)):
        assert candidate_grader().grade(before, config, after, config, actors) == []
    assert legacy_gate_steps(steps) == base["test.yml"]["jobs"]["gate-required"]["steps"]


@pytest.mark.feature("protected-constrained-refresh-candidate")
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run", "python -m pip install --quiet PyYAML==6.0.3 jsonschema==4.25.1"),
        ("run", "python -m pip install --quiet --constraint head/.github/test-requirements.lock PyYAML jsonschema"),
        ("run", "python -m pip install --quiet --constraint .github/other.lock PyYAML jsonschema"),
        ("run", "python -m pip install --quiet --constraint .github/test-requirements.lock PyYAML==6.0.2 jsonschema"),
        (
            "run",
            "python -m pip install --quiet --constraint .github/test-requirements.lock PyYAML jsonschema; echo accepted",
        ),
        ("working-directory", "${{ github.workspace }}/head"),
    ],
)
def test_the_candidate_refuses_unconstrained_or_altered_installs(field: str, value: str) -> None:
    base, head, config, actors = _forms()
    steps = head["test.yml"]["jobs"]["gate-required"]["steps"]
    steps[:-1] = candidate_grader()._lab_refresh_steps()
    steps[2][field] = value
    assert candidate_grader().grade(base, config, head, config, actors)
    with pytest.raises(AssertionError):
        legacy_gate_steps(steps)


@pytest.mark.feature("protected-constrained-refresh-candidate")
@pytest.mark.parametrize("form", ["legacy", "locked"])
def test_the_workflow_helper_preserves_the_original_aggregate(form: str) -> None:
    base, _, _, _ = _forms()
    steps = copy.deepcopy(base["test.yml"]["jobs"]["gate-required"]["steps"])
    expected = copy.deepcopy(steps)
    if form == "locked":
        steps[0]["env"]["NEEDS"] = CURRENT_NEEDS
        steps = candidate_grader()._lab_refresh_steps() + steps
    assert legacy_gate_steps(steps) == expected


@pytest.mark.feature("protected-constrained-refresh-candidate")
@pytest.mark.parametrize("change", ["prefix", "binding", "extra", "name"])
def test_the_workflow_helper_refuses_unreviewed_aggregate_forms(change: str) -> None:
    base, _, _, _ = _forms()
    steps: list[dict[str, Any]] = candidate_grader()._lab_refresh_steps() + copy.deepcopy(
        base["test.yml"]["jobs"]["gate-required"]["steps"]
    )
    steps[-1]["env"]["NEEDS"] = CURRENT_NEEDS
    if change == "prefix":
        steps[0]["with"]["ref"] = "head"
    elif change == "binding":
        steps[-1]["env"]["NEEDS"] = "${{ toJSON(needs) }}"
    elif change == "extra":
        steps.insert(0, {"run": "echo extra"})
    else:
        steps[-1]["name"] = "Other aggregate"
    with pytest.raises((AssertionError, StopIteration)):
        legacy_gate_steps(steps)
