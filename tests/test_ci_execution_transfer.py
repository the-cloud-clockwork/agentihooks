import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
ACTIONS = ROOT / ".github" / "actions"
UPLOAD = "actions/upload-artifact@v4"
DOWNLOAD = "actions/download-artifact@v8.0.2"
RESTORE = "actions/cache/restore@v4"
SAVE = "actions/cache/save@v4"
SCRIPT = "actions/github-script@v7"
COMPOSITES: dict[str, tuple[dict[str, tuple[bool, object]], list[str]]] = {
    "retry-upload": (
        {
            "name": (True, None),
            "path": (True, None),
            "retention-days": (True, None),
            "include-hidden-files": (False, "false"),
            "if-no-files-found": (False, "warn"),
            "attempt-seconds": (False, "120"),
            "settle-seconds": (False, "120"),
            "after-cancel": (False, "false"),
        },
        [UPLOAD, SCRIPT, UPLOAD, SCRIPT, UPLOAD],
    ),
    "retry-download": (
        {
            "name": (True, None),
            "path": (False, ""),
            "client-id": (False, ""),
            "private-key": (False, ""),
            "verify": (False, ""),
        },
        [DOWNLOAD, "actions/create-github-app-token@v3.2.0"],
    ),
    "await-download": ({"name": (True, None)}, [DOWNLOAD] * 14),
    "pattern-download": ({"pattern": (True, None), "path": (True, None), "separate": (False, "false")}, [SCRIPT]),
    "retry-cache": ({"key": (True, None), "path": (True, None), "fail-on-cache-miss": (True, None)}, [RESTORE] * 3),
    "browser-cache": ({}, [RESTORE, SAVE]),
    "input-key": ({"job": (True, None), "base": (False, ""), "environment": (False, "")}, [RESTORE]),
    "input-key/save": ({"key": (True, None)}, [SAVE]),
    "test-env-key": ({"python-version": (True, None)}, []),
}


def _action(name: str) -> dict[str, Any]:
    return yaml.safe_load((ACTIONS / name / "action.yml").read_text())


def _steps(name: str) -> list[dict[str, Any]]:
    return _action(name)["runs"]["steps"]


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize("name", sorted(COMPOSITES))
def test_reused_composites_keep_their_inputs_and_native_transport(name: str) -> None:
    inputs, uses = COMPOSITES[name]
    declared = _action(name).get("inputs") or {}
    assert {key: (bool(spec.get("required", False)), spec.get("default")) for key, spec in declared.items()} == inputs
    assert [step["uses"] for step in _steps(name) if "uses" in step] == uses


@pytest.mark.feature("protected-execution-artifact-cache")
def test_retry_upload_keeps_three_bounded_attempts_and_its_cancel_intent() -> None:
    steps = _steps("retry-upload")
    attempts = [step for step in steps if step.get("uses") == UPLOAD]
    assert [step.get("continue-on-error", False) for step in attempts] == [True, True, False]
    assert all("(inputs.after-cancel == 'true' || !cancelled())" in step["if"] for step in attempts)
    disarms = [step for step in steps if 'watchdog.sh" disarm' in step.get("run", "")]
    assert len(disarms) == 3
    assert all(step["if"].startswith("always() && ") for step in disarms)
    waits = [int(found) for step in steps for found in re.findall(r"sleep (\d+)", step.get("run", ""))]
    assert waits == [10, 20]


@pytest.mark.feature("protected-execution-artifact-cache")
def test_retry_download_reads_this_run_with_three_bounded_attempts() -> None:
    steps = _steps("retry-download")
    primary = steps[0]
    assert primary["uses"] == DOWNLOAD
    assert set(primary["with"]) == {"name", "path"}
    fallback = next(step for step in steps if "ATTEMPT_SECONDS" in step.get("env", {}))
    assert fallback["env"]["ATTEMPT_SECONDS"] == "60"
    assert fallback["env"]["WAIT_SECONDS"] == "5"
    assert "for attempt in 1 2 3" in fallback["run"]
    assert "actions/runs/$GITHUB_RUN_ID/artifacts" in fallback["run"]


@pytest.mark.feature("protected-execution-artifact-cache")
def test_await_download_polls_this_run_into_the_workspace_root_for_eighteen_minutes() -> None:
    steps = _steps("await-download")
    downloads = [step for step in steps if step.get("uses") == DOWNLOAD]
    assert all(step["with"] == {"name": "${{ inputs.name }}", "path": "${{ github.workspace }}"} for step in downloads)
    assert all(step.get("continue-on-error") for step in downloads)
    assert sum(int(found) for step in steps for found in re.findall(r"sleep (\d+)", step.get("run", ""))) == 1080
    assert "exit 1" in steps[-1]["run"]


@pytest.mark.feature("protected-execution-artifact-cache")
def test_pattern_download_keeps_its_bounded_fetch() -> None:
    text = (ACTIONS / "pattern-download" / "fetch.py").read_text()
    constants = dict(re.findall(r"^(TIMEOUT|DEADLINE|TRIES|PAUSE|PARALLEL) = (\S+)$", text, re.MULTILINE))
    assert constants == {"TIMEOUT": "15", "DEADLINE": "45.0", "TRIES": "3", "PAUSE": "2.0", "PARALLEL": "5"}


@pytest.mark.feature("protected-execution-artifact-cache")
def test_retry_cache_restores_one_exact_key_three_times() -> None:
    steps = _steps("retry-cache")
    assert [step.get("if") for step in steps] == [
        None,
        "steps.first.outcome == 'failure'",
        "steps.second.outcome == 'failure'",
    ]
    assert [step.get("continue-on-error", False) for step in steps] == [True, True, False]
    assert all(step["env"] == {"SEGMENT_DOWNLOAD_TIMEOUT_MINS": "1"} for step in steps)
    assert all("restore-keys" not in step["with"] for step in steps)


@pytest.mark.feature("protected-execution-artifact-cache")
def test_browser_cache_saves_only_after_a_dev_push_miss() -> None:
    save = next(step for step in _steps("browser-cache") if step.get("uses") == SAVE)
    assert save["if"] == (
        "steps.launch.outputs.ready != 'true' && steps.cache.outputs.cache-hit != 'true'"
        " && github.event_name == 'push' && github.ref == 'refs/heads/dev'"
    )
    assert save["with"]["key"] == "${{ steps.cache.outputs.cache-primary-key }}"


@pytest.mark.feature("protected-execution-artifact-cache")
def test_input_key_lookup_and_test_env_key_read_the_workspace_root() -> None:
    assert _steps("input-key")[0]["run"].startswith("python3 -I scripts/ci_input_key.py ")
    inputs = _steps("test-env-key")[0]["env"]["KEY_INPUTS"]
    paths = re.findall(r"'([^']+)'", inputs)
    assert paths == [
        "pyproject.toml",
        ".github/test-excludes.txt",
        ".github/test-constraints.txt",
        ".github/test-requirements.lock",
    ]
    assert not any(path.startswith("source/") for path in paths)
