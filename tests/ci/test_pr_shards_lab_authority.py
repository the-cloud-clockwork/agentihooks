from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import gate_protected

ROOT = Path(__file__).resolve().parents[2]


def _jobs() -> dict[str, Any]:
    return dict(yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"])


@pytest.mark.feature("pr-shards-lab-authority-quick")
@pytest.mark.parametrize(
    ("gate", "condition"),
    [
        (
            "unit",
            "${{ !cancelled() && (github.event_name != 'merge_group' || needs.queue-order.result == 'success')"
            " && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success')"
            " && (github.event_name != 'pull_request' || needs.select.outputs.scope == 'full')"
            " && fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['unit'] != true }}",
        ),
        (
            "unit-selected",
            "${{ !cancelled() && github.event_name == 'pull_request' && needs.select.result == 'success'"
            " && needs.select.outputs.scope == 'selected'"
            " && fromJSON(needs.lab-verdict.outputs.authoritative || '{}')['unit-selected'] != true }}",
        ),
    ],
)
def test_shards_preserve_their_gate_decisions(gate: str, condition: str) -> None:
    job = _jobs()[gate]
    sources = set(job["needs"]) & {"lab-verdict", "lab-authority"}
    assert len(sources) == 1
    source = sources.pop()
    assert (
        job["if"].replace(f"needs.{source}.outputs.authoritative", "needs.lab-verdict.outputs.authoritative")
        == condition
    )


@pytest.mark.feature("pr-shards-lab-authority-quick")
def test_quick_authority_reads_only_the_protected_prefix() -> None:
    jobs = _jobs()
    verdict = jobs["lab-verdict"]
    expected = deepcopy(verdict)
    expected["outputs"] = {"authoritative": "${{ steps.authority.outputs.authoritative }}"}
    authority = next(index for index, step in enumerate(expected["steps"]) if step.get("id") == "authority")
    expected["steps"] = [
        gate_protected.LAB_PINNED_INSTALL if step == gate_protected.LAB_INSTALL else step
        for step in expected["steps"][: authority + 1]
    ]
    assert jobs.get("lab-authority") == expected
    assert gate_protected.LAB_PINNED_INSTALL in expected["steps"]
    assert len(expected["steps"]) == 4
    assert verdict["steps"][-1]["id"] == "verdict"
    assert "lab-verdict" in jobs["gate-required"]["needs"]
    assert "lab-authority" not in jobs["gate-required"]["needs"]


@pytest.mark.feature("pr-shards-lab-authority-quick")
def test_shards_become_ready_without_the_lab_verdict_wait() -> None:
    jobs = _jobs()
    for gate, needs in (
        ("unit", ["split", "select", "admission", "lab-authority", "queue-order"]),
        ("unit-selected", ["select", "lab-authority"]),
    ):
        assert jobs[gate]["needs"] == needs
        assert f"fromJSON(needs.lab-authority.outputs.authoritative || '{{}}')['{gate}'] != true" in jobs[gate]["if"]


@pytest.mark.feature("gates-lab-authority-quick")
def test_only_the_verdict_readers_wait_for_the_lab_poll() -> None:
    jobs = _jobs()
    readers = {
        source: {name for name, job in jobs.items() if source in job.get("needs", [])}
        for source in ("lab-authority", "lab-verdict")
    }
    assert readers == {
        "lab-authority": {
            "semgrep",
            "writer-lock",
            "test-count",
            "unit",
            "unit-selected",
            "shard-check",
            "sonar",
            "docs",
            "lint",
            "type-gate",
            "mutation",
        },
        "lab-verdict": {"sonar-prepare", "stage-budget", "queue-fail-fast", "gate-required", "promotion-ready"},
    }


@pytest.mark.feature("gates-lab-authority-quick")
def test_a_gate_reads_the_lab_only_through_the_job_it_needs() -> None:
    for name, job in _jobs().items():
        condition = str(job.get("if", ""))
        for source in ("lab-authority", "lab-verdict"):
            if f"needs.{source}." in condition:
                assert source in job["needs"], name
