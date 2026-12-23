from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import ci_reuse, ci_runner_trust, ci_wiring, gate_protected

ROOT = Path(__file__).resolve().parents[1]
CURRENT_NEEDS = "${{ steps.current-lab-verdict.outputs.needs || toJSON(needs) }}"


from tests.gate_workflow_forms import candidate_grader


@pytest.fixture(params=["active", "constrained"], autouse=True)
def _renderer(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.param == "constrained":
        monkeypatch.setitem(globals(), "gate_protected", candidate_grader())


def _forms() -> tuple[dict[str, Any], dict[str, Any], ci_wiring.Wiring, dict[str, Any]]:
    base = ci_wiring.load(ROOT)
    job = base["test.yml"]["jobs"]["gate-required"]
    aggregate = next(step for step in job["steps"] if step.get("name") == "Require every gate to succeed")
    aggregate["run"] = aggregate["run"].replace(ci_reuse.GATE_LAB_VERDICT, ci_reuse.QUEUE_LAB_VERDICT)
    aggregate["run"] = aggregate["run"].replace(*reversed(ci_reuse.QUEUE_RATCHET_REQUIRED))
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
    condition = "${{ (github.event_name == 'pull_request' || github.event_name == 'merge_group') && needs.lab-verdict.result == 'success' && needs.lab-verdict.outputs.authoritative != '{}' && needs.lab-verdict.outputs.authoritative != '' }}"
    assert all(step["if"] == condition for step in steps)
    assert steps[0]["uses"] == "actions/checkout@v4"
    assert steps[0]["with"] == {
        "ref": "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha }}",
        "path": "grader",
        "persist-credentials": False,
    }
    assert steps[1]["uses"] == "actions/setup-python@v5"
    assert steps[1]["with"] == {"python-version": "3.12"}
    if "working-directory" in steps[2]:
        assert steps[2]["working-directory"] == "${{ github.workspace }}/grader"
        assert steps[2]["run"] == (
            "python -m pip install --quiet --constraint .github/test-requirements.lock PyYAML jsonschema"
        )
    else:
        assert steps[2]["run"] == "python -m pip install --quiet PyYAML==6.0.3 jsonschema==4.25.1"
    assert steps[3]["uses"] == "actions/create-github-app-token@v3.2.0"
    assert steps[3]["id"] == "current-lab-token"
    assert steps[3]["with"] == {
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
        "repositories": "${{ github.event.repository.name }}",
        "permission-checks": "read",
    }
    assert steps[4]["id"] == "current-lab-verdict"
    assert steps[4]["working-directory"] == "${{ github.workspace }}/grader"
    assert steps[4]["env"] == {
        "GH_TOKEN": "${{ steps.current-lab-token.outputs.token }}",
        "NEEDS": "${{ toJSON(needs) }}",
        "HEAD": "${{ github.event.pull_request.head.sha || github.event.merge_group.head_sha }}",
        "LAB_APP": "${{ vars.AGENTIHOOKS_LAB_APP }}",
    }
    assert "from scripts.ci_lab_verdict import fetcher, lab_outputs" in steps[4]["run"]
    assert "app, 0)" in steps[4]["run"]


@pytest.mark.feature("protected-current-lab-verdict-transport")
@pytest.mark.parametrize("app", ["trusted-app", ""])
def test_current_lab_transport_preserves_original_results_and_refuses_a_missing_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str
) -> None:
    authority = json.dumps({"lint": True, "type-gate": True, "test-count": True})
    needs = {
        "lab-verdict": {
            "result": "success",
            "outputs": {
                "authoritative": authority,
                "lab_lint": "failure",
                "lab_type-gate": "failure",
                "lab_test-count": "failure",
                "retained": "original",
            },
        },
        "docs": {"result": "failure", "outputs": {"retained": "original"}},
    }
    checks = object()
    fetch = Mock(return_value=checks)
    reader = Mock(
        return_value={
            "lab_lint": "success",
            "lab_type-gate": "success",
            "lab_test-count": "success",
            "authoritative": "forged",
            "retained": "forged",
        }
    )
    monkeypatch.setattr("scripts.ci_lab_verdict.fetcher", fetch)
    monkeypatch.setattr("scripts.ci_lab_verdict.lab_outputs", reader)
    output = tmp_path / "output"
    monkeypatch.setenv("NEEDS", json.dumps(needs))
    monkeypatch.setenv("HEAD", "a" * 40)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repository")
    monkeypatch.setenv("LAB_APP", app)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    run = gate_protected._lab_refresh_steps()[4]["run"]
    code = compile(run.removeprefix("python - <<'PY'\n").removesuffix("PY\n"), "<current-lab-verdict>", "exec")
    if not app:
        with pytest.raises(ValueError, match="no lab App is named"):
            exec(code, {})
        fetch.assert_not_called()
        reader.assert_not_called()
        assert not output.exists()
    else:
        exec(code, {})
        fetch.assert_called_once_with("owner/repository", "a" * 40)
        reader.assert_called_once_with(Path("."), authority, checks, "trusted-app", 0)
        lines = output.read_text().splitlines()
        assert len(lines) == 1
        key, value = lines[0].split("=", 1)
        assert key == "needs"
        expected = json.loads(json.dumps(needs))
        expected["lab-verdict"]["outputs"].update(
            {
                "lab_lint": "success",
                "lab_type-gate": "success",
                "lab_test-count": "success",
            }
        )
        assert json.loads(value) == expected


@pytest.mark.feature("protected-current-lab-verdict-transport")
def test_current_lab_transport_names_every_named_step_exactly() -> None:
    steps = gate_protected._lab_refresh_steps()
    assert [step.get("name") for step in steps] == [
        None,
        None,
        "Install the current lab verdict dependencies",
        "Mint a current lab checks read token",
        "Read current authoritative lab verdicts",
    ]
    assert [step.get("id") for step in steps] == [None, None, None, "current-lab-token", "current-lab-verdict"]


@pytest.mark.feature("protected-current-lab-verdict-transport")
def test_the_refresh_prefix_is_stripped_only_from_the_exact_shape() -> None:
    prefix = gate_protected._lab_refresh_steps()
    aggregate = {"name": "Require", "env": {"NEEDS": CURRENT_NEEDS}}
    stripped = gate_protected._without_lab_refresh([*prefix, aggregate])
    assert stripped == [{"name": "Require", "env": {"NEEDS": "${{ toJSON(needs) }}"}}]
    assert aggregate["env"]["NEEDS"] == CURRENT_NEEDS
    for steps in (None, "steps", [], [aggregate], [*prefix[:-1], aggregate]):
        assert gate_protected._without_lab_refresh(steps) is steps
    changed = [{**prefix[0], "if": "true"}, *prefix[1:], aggregate]
    assert gate_protected._without_lab_refresh(changed) is changed
    for last in ("aggregate", {"name": "Require"}, {"env": "NEEDS"}, {"env": {"NEEDS": "${{ toJSON(needs) }}"}}):
        steps = [*prefix, last]
        assert gate_protected._without_lab_refresh(steps) is steps
