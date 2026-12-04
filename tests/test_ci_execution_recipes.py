import hashlib
import json
from importlib import import_module

import pytest

from scripts import ci_branch_lanes, ci_runner_classes, ci_runner_trust

pytestmark = pytest.mark.unit


@pytest.mark.feature("protected-execution-native-recipes")
def test_installed_command_contract_remains_accepted() -> None:
    contract = ci_runner_trust.executor_contract()
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract}) == []
    table = {
        f"{ci_runner_trust.EXECUTOR_FILE}/admission": "hosted",
        f"{ci_runner_trust.EXECUTOR_FILE}/execute": "admitted",
    }
    assert ci_runner_classes.check({ci_runner_trust.EXECUTOR_FILE: contract}, table, {}) == []
    assert ci_branch_lanes.protected_executor(contract)
    digest = hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert digest == "0bbb04beff00ce6705a61f04662174a08bf34392216e331f012c82d01a5aee06"


@pytest.mark.feature("protected-execution-native-recipes")
def test_candidate_renders_ordered_native_setup_actions() -> None:
    contract = import_module("scripts.ci_executor").candidate_contract()
    steps = contract["jobs"]["execute_toolchain"]["steps"]
    assert [step["uses"] for step in steps if "uses" in step] == [
        "actions/checkout@v4",
        "actions/setup-python@v5",
        "astral-sh/setup-uv@v10.2.0",
        "azure/setup-helm@v4",
        "docker/setup-buildx-action@v3",
    ]
    assert steps[1]["run"] == 'test "$(git rev-parse HEAD)" = "$ADMITTED"'
