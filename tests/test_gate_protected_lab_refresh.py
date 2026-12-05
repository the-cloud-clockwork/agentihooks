from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_runner_trust, ci_wiring, gate_protected

ROOT = Path(__file__).resolve().parents[1]
CURRENT_NEEDS = "${{ steps.current-lab-verdict.outputs.needs || toJSON(needs) }}"


def _forms() -> tuple[dict[str, Any], dict[str, Any], ci_wiring.Wiring, dict[str, Any]]:
    base = ci_wiring.load(ROOT)
    job = base["test.yml"]["jobs"]["gate-required"]
    aggregate = next(step for step in job["steps"] if step.get("name") == "Require every gate to succeed")
    aggregate["env"]["NEEDS"] = "${{ toJSON(needs) }}"
    job["steps"] = [aggregate]
    head = copy.deepcopy(base)
    config = json.loads((ROOT / ci_wiring.CONFIG).read_text())
    actors = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    steps = head["test.yml"]["jobs"]["gate-required"]["steps"]
    steps[0]["env"]["NEEDS"] = CURRENT_NEEDS
    head["test.yml"]["jobs"]["gate-required"]["steps"] = gate_protected._lab_refresh_steps() + steps
    return base, head, config, actors


@pytest.mark.feature("protected-current-lab-verdict-transport")
def test_the_exact_current_lab_transport_and_its_revert_are_admitted() -> None:
    base, head, config, actors = _forms()
    assert gate_protected.grade(base, config, head, config, actors) == []
    assert gate_protected.grade(head, config, base, config, actors) == []
    assert gate_protected.grade(head, config, head, config, actors) == []


@pytest.mark.feature("protected-current-lab-verdict-transport")
def test_current_lab_transport_acceptance_survives_workflow_adoption(monkeypatch: pytest.MonkeyPatch) -> None:
    original, adopted, config, actors = _forms()

    def load_adopted(root: object) -> dict[str, Any]:
        return copy.deepcopy(adopted)

    monkeypatch.setattr(ci_wiring, "load", load_adopted)
    base, head, _, _ = _forms()
    assert base == original
    assert head == adopted
    assert gate_protected.grade(base, config, head, config, actors) == []
    assert gate_protected.grade(head, config, base, config, actors) == []


@pytest.mark.feature("protected-current-lab-verdict-transport")
@pytest.mark.parametrize(
    ("step", "field", "value"),
    [
        (0, "if", "${{ always() }}"),
        (0, "with", {"ref": "${{ github.sha }}", "path": "grader", "persist-credentials": False}),
        (3, "with", {"permission-checks": "write"}),
        (4, "working-directory", "${{ github.workspace }}"),
        (4, "env", {"HEAD": "${{ github.sha }}", "LAB_APP": "another-app"}),
        (4, "run", 'echo needs={} >> "$GITHUB_OUTPUT"'),
        (5, "env", {"NEEDS": "${{ toJSON(needs) }}"}),
    ],
)
def test_modified_current_lab_transports_are_refused(step: int, field: str, value: object) -> None:
    base, head, config, actors = _forms()
    head["test.yml"]["jobs"]["gate-required"]["steps"][step][field] = value
    assert gate_protected.grade(base, config, head, config, actors)


@pytest.mark.feature("protected-current-lab-verdict-transport")
@pytest.mark.parametrize("missing", ["lab-verdict", "docs", "lint-actions"])
def test_current_lab_transport_retains_every_original_gate_dependency(missing: str) -> None:
    base, head, config, actors = _forms()
    head["test.yml"]["jobs"]["gate-required"]["needs"].remove(missing)
    assert gate_protected.grade(base, config, head, config, actors)


@pytest.mark.feature("protected-current-lab-verdict-transport")
def test_current_lab_transport_does_not_admit_additional_steps_or_a_longer_timeout() -> None:
    base, head, config, actors = _forms()
    head["test.yml"]["jobs"]["gate-required"]["steps"].append({"run": "true"})
    assert gate_protected.grade(base, config, head, config, actors)
    base, head, config, actors = _forms()
    head["test.yml"]["jobs"]["gate-required"]["timeout-minutes"] = 6
    assert gate_protected.grade(base, config, head, config, actors)


@pytest.mark.feature("protected-current-lab-verdict-transport")
def test_current_lab_transport_keeps_the_protected_reader_and_read_only_token() -> None:
    steps = gate_protected._lab_refresh_steps()
    assert steps[0]["with"] == {
        "ref": "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}",
        "path": "grader",
        "persist-credentials": False,
    }
    assert steps[3]["with"] == {
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
        "repositories": "${{ github.event.repository.name }}",
        "permission-checks": "read",
    }
    assert steps[4]["working-directory"] == "${{ github.workspace }}/grader"
    assert steps[4]["env"]["HEAD"] == "${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha }}"
    assert steps[4]["env"]["LAB_APP"] == "${{ vars.AGENTIHOOKS_LAB_APP }}"
    assert "from scripts.ci_lab_verdict import fetcher, lab_outputs" in steps[4]["run"]
    assert "app, 0)" in steps[4]["run"]
