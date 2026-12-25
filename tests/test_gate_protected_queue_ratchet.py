"""The protected grader's acceptance of the Gate Required aggregation that requires the coverage ratchet in merge groups."""

import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_reuse, gate_protected

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
STEPS = "The head's Gate — Required changes its steps; the protected branch grades with its own."


def _workflows() -> dict[str, Any]:
    return {path.name: yaml.safe_load(path.read_text()) for path in (ROOT / ".github/workflows").glob("*.yml")}


def _queue_needs(ratchet: str | None) -> dict[str, dict[str, Any]]:
    needs: dict[str, dict[str, Any]] = {
        name: {"result": "success"} for name in ("select", "split", "shard-check", "test-count", "collect")
    }
    needs["select"]["outputs"] = {"scope": "full"}
    needs.update(
        {
            "unit": {"result": "success"},
            "unit-lost": {"result": "skipped"},
            "unit-rerun": {"result": "skipped"},
            "queue-fail-fast": {"result": "success"},
            "lint-actions": {"result": "skipped"},
        }
    )
    if ratchet is not None:
        needs["coverage-ratchet"] = {"result": ratchet}
    return needs


def _passes(run: str, needs: dict[str, dict[str, Any]]) -> bool:
    env = dict(os.environ, EVENT="merge_group", NEEDS=json.dumps(needs), MUTATION="false", REUSED="false", KIND="false")
    return subprocess.run(["bash", "-e", "-c", run], env=env, capture_output=True, text=True).returncode == 0


def _split_steps() -> list[dict[str, Any]]:
    return ci_reuse.split_required(
        ci_reuse.lost_rerun(ci_reuse.gate_steps(queue_tier=True, consolidated=True, promotion=True, watcher_loss=True))
    )


@pytest.mark.parametrize("rendering", ["unchanged", "ratchet", "pull request list"])
@pytest.mark.feature("gate-required-queue-ratchet-rendering")
def test_the_grader_accepts_the_repository_gate_with_the_queue_ratchet_and_refuses_other_edits(
    rendering: str,
) -> None:
    base = _workflows()
    head = copy.deepcopy(base)
    gate = head["test.yml"]["jobs"]["gate-required"]
    [step, *rest] = getattr(gate_protected, "_without_lab_refresh")(gate["steps"])
    plain = [{**step, "run": step["run"].replace(*reversed(ci_reuse.QUEUE_RATCHET_REQUIRED))}, *rest]
    base["test.yml"]["jobs"]["gate-required"]["steps"] = plain
    gate["steps"] = plain
    if rendering == "ratchet":
        gate["steps"] = ci_reuse.queue_ratchet_required(plain)
    elif rendering == "pull request list":
        run = plain[0]["run"].replace('["select", "collect",', '["select", "coverage-ratchet", "collect",', 1)
        assert run != plain[0]["run"]
        gate["steps"] = [{**plain[0], "run": run}, *rest]
    unchanged = gate_protected.grade(base, {}, copy.deepcopy(base), {})
    problems = gate_protected.grade(base, {}, head, {})
    assert STEPS not in unchanged
    assert sorted(problems) == sorted(unchanged + ([STEPS] if rendering == "pull request list" else []))


@pytest.mark.parametrize("ratchet", ["success", "failure", "cancelled", "skipped", None])
@pytest.mark.feature("gate-required-queue-ratchet-rendering")
def test_the_queue_ratchet_rendering_requires_the_ratchet_to_succeed_in_a_merge_group(ratchet: str | None) -> None:
    [step] = ci_reuse.queue_ratchet_required(_split_steps())
    [plain] = _split_steps()
    assert _passes(step["run"], _queue_needs(ratchet)) == (ratchet == "success")
    assert _passes(plain["run"], _queue_needs(ratchet)) == (ratchet in {"skipped", None})


@pytest.mark.parametrize("aggregation", ["unsplit", "merge group list twice"])
@pytest.mark.feature("gate-required-queue-ratchet-rendering")
def test_the_queue_ratchet_refuses_an_aggregation_without_one_split_merge_group_list(aggregation: str) -> None:
    [step] = ci_reuse.gate_steps(queue_tier=True, consolidated=True) if aggregation == "unsplit" else _split_steps()
    run = step["run"] * (2 if aggregation == "merge group list twice" else 1)
    with pytest.raises(ValueError, match="^The queue ratchet needs a split aggregation"):
        ci_reuse.queue_ratchet_required([{**step, "run": run}])
