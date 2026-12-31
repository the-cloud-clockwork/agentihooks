import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_branch_lanes, ci_runner_classes, ci_runner_trust
from scripts.ci_executor import ActionStep, CheckoutStep, Recipe, Revision, RunStep, candidate_contract, is_candidate
from scripts.ci_executor.steps import render_steps
from scripts.ci_executor.transfer import check
from tests.test_ci_runner_trust import POLICY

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
    "await-download": ({"name": (True, None), "path": (False, "")}, [DOWNLOAD] * 14),
    "pattern-download": ({"pattern": (True, None), "path": (True, None), "separate": (False, "false")}, [SCRIPT]),
    "retry-cache": ({"key": (True, None), "path": (True, None), "fail-on-cache-miss": (True, None)}, [RESTORE] * 3),
    "browser-cache": ({}, [RESTORE, SAVE]),
    "input-key": (
        {"job": (True, None), "base": (False, ""), "environment": (False, ""), "root": (False, "")},
        [RESTORE],
    ),
    "input-key/save": ({"key": (True, None)}, [SAVE]),
    "test-env-key": ({"python-version": (True, None), "root": (False, "")}, []),
}
PROTECTED = CheckoutStep(
    Revision.PROTECTED, "protected", {"sparse-checkout": ".github/actions", "sparse-checkout-cone-mode": False}
)
KEY = "executor-${{ runner.os }}-${{ github.run_id }}"
REPORT: dict[str, Any] = {"name": "report", "path": "source/report", "retention-days": 7}
TRANSFER = "executor-transfer-${{ runner.os }}-${{ github.run_id }}-${{ github.run_attempt }}"


def _action(name: str) -> dict[str, Any]:
    return yaml.safe_load((ACTIONS / name / "action.yml").read_text())


def _steps(name: str) -> list[dict[str, Any]]:
    return _action(name)["runs"]["steps"]


def _composite(name: str, inputs: dict[str, Any]) -> ActionStep:
    return ActionStep(f"./.github/actions/{name}", inputs, Revision.PROTECTED, "protected")


def _render(*steps: ActionStep | CheckoutStep | RunStep) -> list[dict[str, Any]]:
    return render_steps(Recipe("reviewed", (PROTECTED, *steps)))


def _transfers(contract: dict[str, Any], uses: str) -> dict[str, Any]:
    return next(step for step in contract["jobs"]["execute_transfers"]["steps"] if step.get("uses") == uses)


def _index(steps: list[dict[str, Any]], text: str) -> int:
    return next(index for index, step in enumerate(steps) if text == step.get("uses") or text in step.get("run", ""))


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
def test_await_download_polls_this_run_into_its_path_for_eighteen_minutes() -> None:
    steps = _steps("await-download")
    downloads = [step for step in steps if step.get("uses") == DOWNLOAD]
    expected = {"name": "${{ inputs.name }}", "path": "${{ inputs.path || github.workspace }}"}
    assert all(step["with"] == expected for step in downloads)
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
def test_input_key_and_test_env_key_read_their_root_prefix() -> None:
    key = _steps("input-key")[0]
    assert key["working-directory"] == "${{ inputs.root || '.' }}"
    assert key["run"].startswith("python3 -I scripts/ci_input_key.py ")
    inputs = _steps("test-env-key")[0]["env"]["KEY_INPUTS"]
    assert re.findall(r"'([^']+)'", inputs) == [
        "{0}pyproject.toml",
        "{0}.github/test-excludes.txt",
        "{0}.github/test-constraints.txt",
        "{0}.github/test-requirements.lock",
        "{0}scripts/packaging/brain.lock",
    ]
    assert inputs.count(", inputs.root)") == 5


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    ("uses", "inputs"),
    [
        (
            UPLOAD,
            REPORT
            | {
                "path": "source/report\n!source/report/skip",
                "include-hidden-files": True,
                "if-no-files-found": "error",
                "overwrite": True,
            },
        ),
        (UPLOAD, REPORT | {"retention-days": 1}),
        (UPLOAD, REPORT | {"retention-days": 90}),
        (DOWNLOAD, {"name": "report", "path": "source/received"}),
        (DOWNLOAD, {"name": "report", "path": "source"}),
        (DOWNLOAD, {"pattern": "report-*", "path": "source/received", "merge-multiple": True}),
        (
            RESTORE,
            {
                "key": KEY,
                "path": "source/.venv",
                "restore-keys": "executor-${{ runner.os }}-",
                "lookup-only": True,
                "fail-on-cache-miss": False,
            },
        ),
        (SAVE, {"key": KEY + "-${{ hashFiles('source/uv.lock', 'source/pyproject.toml') }}", "path": "source/.venv"}),
    ],
)
def test_native_transfers_render_with_their_inputs(uses: str, inputs: dict[str, Any]) -> None:
    assert _render(ActionStep(uses, inputs))[-1] == {"uses": uses, "with": inputs}


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    ("name", "inputs"),
    [
        (
            "retry-upload",
            REPORT
            | {
                "retention-days": 14,
                "include-hidden-files": True,
                "if-no-files-found": "ignore",
                "attempt-seconds": 120,
                "settle-seconds": 60,
                "after-cancel": True,
            },
        ),
        ("retry-download", {"name": "report", "path": "source/received", "verify": "test -s received/report.json"}),
        ("pattern-download", {"pattern": "leaks-*\nreport", "path": "source/received", "separate": True}),
        ("retry-cache", {"key": KEY, "path": "source/baseline", "fail-on-cache-miss": True}),
        ("browser-cache", {}),
        ("input-key/save", {"key": KEY}),
    ],
)
def test_reused_composites_render_from_the_protected_checkout(name: str, inputs: dict[str, Any]) -> None:
    assert _render(_composite(name, inputs))[-1] == {"uses": f"./protected/.github/actions/{name}", "with": inputs}


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    "selection",
    [
        {"run-id": "4711"},
        {"run-id": "${{ inputs.run }}"},
        {"repository": "the-cloud-clockwork/agentibrain-kernel"},
        {"github-token": "${{ github.token }}"},
        {"artifact-ids": "1"},
    ],
)
def test_downloads_read_only_this_run(selection: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _render(ActionStep(DOWNLOAD, {"name": "report", "path": "source/received"} | selection))


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize("name", ["", "${{ inputs.name }}", "report/../x", "-report", "r" * 101, 7])
def test_artifact_names_are_protected_literals(name: Any) -> None:
    for step in (
        ActionStep(UPLOAD, REPORT | {"name": name}),
        _composite("retry-download", {"name": name, "path": "source/received"}),
        _composite("pattern-download", {"pattern": name, "path": "source/received"}),
    ):
        with pytest.raises(ValueError):
            _render(step)


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize("retention", [None, 0, 91, "7", True, 7.0])
def test_uploads_keep_a_declared_bounded_retention(retention: object) -> None:
    inputs = {key: value for key, value in REPORT.items() if key != "retention-days"}
    if retention is not None:
        inputs["retention-days"] = retention
    for step in (ActionStep(UPLOAD, inputs), _composite("retry-upload", inputs)):
        with pytest.raises(ValueError):
            _render(step)


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    ("name", "inputs"),
    [
        (
            "retry-download",
            {
                "name": "report",
                "path": "source/received",
                "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
                "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
            },
        ),
        ("retry-download", {"name": "report"}),
        ("retry-download", {"name": "report", "path": "source/received", "verify": "test -s ${{ inputs.file }}"}),
        ("browser-cache", {"path": "source"}),
        ("retry-cache", {"key": KEY, "path": "source/baseline"}),
        ("pattern-download", {"pattern": "report", "path": "source/received", "layout": "flat"}),
        ("retry-upload", REPORT | {"if-no-files-found": "fail"}),
        ("retry-upload", REPORT | {"include-hidden-files": "true"}),
        ("input-key", {"job": "unit", "root": "source/", "base": "${{ github.event.pull_request.base.sha }}"}),
        ("input-key", {"job": "unit", "root": "source/", "environment": "${{ inputs.image }}"}),
        ("test-env-key", {"python-version": "${{ inputs.python }}", "root": "source/"}),
    ],
)
def test_transfer_inputs_are_closed(name: str, inputs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _render(_composite(name, inputs))


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "source/",
        "protected",
        "protected/.github/actions",
        "policy",
        "source/../protected",
        "/tmp/received",
        "~/received",
        "${{ runner.temp }}/received",
        "${{ github.workspace }}",
        "source/*",
    ],
)
def test_transfers_land_inside_the_execution_root(path: str) -> None:
    for step in (
        ActionStep(DOWNLOAD, {"name": "report", "path": path}),
        _composite("retry-download", {"name": "report", "path": path}),
        _composite("pattern-download", {"pattern": "report", "path": path}),
    ):
        with pytest.raises(ValueError):
            _render(step)


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    "path",
    ["protected/.github/actions", "!protected", "policy", "source/../protected", "~/.cache/uv", "source/a\n/tmp/b"],
)
def test_transfers_read_and_restore_inside_the_execution_root(path: str) -> None:
    for step in (
        ActionStep(UPLOAD, REPORT | {"path": path}),
        ActionStep(RESTORE, {"key": KEY, "path": path}),
        ActionStep(SAVE, {"key": KEY, "path": path}),
        _composite("retry-cache", {"key": KEY, "path": path, "fail-on-cache-miss": False}),
    ):
        with pytest.raises(ValueError):
            _render(step)


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    ("budget", "value"),
    [("attempt-seconds", 121), ("attempt-seconds", 0), ("settle-seconds", 121), ("settle-seconds", "60")],
)
def test_retry_budgets_stay_inside_the_composite_bounds(budget: str, value: object) -> None:
    with pytest.raises(ValueError):
        _render(_composite("retry-upload", REPORT | {budget: value}))


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    ("name", "inputs", "rooted"),
    [
        ("await-download", {"name": "report"}, {"path": "source/received"}),
        ("input-key", {"job": "unit", "base": "${{ needs.admission.outputs.base }}"}, {"root": "source/"}),
        ("test-env-key", {"python-version": "3.12"}, {"root": "source/"}),
    ],
)
def test_workspace_root_composites_read_and_land_in_the_execution_root(
    name: str, inputs: dict[str, Any], rooted: dict[str, str]
) -> None:
    for wrong in ({}, dict.fromkeys(rooted, "protected/"), dict.fromkeys(rooted, "")):
        with pytest.raises(ValueError):
            _render(_composite(name, inputs | wrong))
    assert _render(_composite(name, inputs | rooted))[-1] == {
        "uses": f"./protected/.github/actions/{name}",
        "with": inputs | rooted,
    }


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    "key",
    [
        "",
        "${{ runner.os }}-executor",
        "executor-${{ inputs.key }}",
        "executor-${{ github.ref }}",
        "executor-${{ hashFiles('pyproject.toml') }}",
        "executor-${{ hashFiles('source/../policy') }}",
        "executor-${{ hashFiles('source/*.lock') }}",
        "executor key",
        "e" * 513,
    ],
)
def test_cache_keys_read_protected_values_only(key: str) -> None:
    for step in (
        ActionStep(RESTORE, {"key": key, "path": "source/cache"}),
        ActionStep(SAVE, {"key": key, "path": "source/cache"}),
        _composite("retry-cache", {"key": key, "path": "source/cache", "fail-on-cache-miss": True}),
        _composite("input-key/save", {"key": key}),
    ):
        with pytest.raises(ValueError):
            _render(step)


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize(
    "restore", ["other-", "e", "executor", "executor-${{ inputs.family }}-", "executor-${{ runner.os }}-\nother-"]
)
def test_restore_keys_stay_prefixes_of_their_key(restore: str) -> None:
    with pytest.raises(ValueError):
        _render(ActionStep(RESTORE, {"key": KEY, "path": "source/cache", "restore-keys": restore}))


@pytest.mark.feature("protected-execution-artifact-cache")
def test_transfer_composites_run_only_from_the_protected_checkout() -> None:
    with pytest.raises(ValueError):
        render_steps(
            Recipe("reviewed", (ActionStep("./.github/actions/retry-upload", REPORT, Revision.HEAD, "source"),))
        )
    with pytest.raises(ValueError):
        check(".github/actions/retry-cache", {"key": KEY, "path": "source/cache", "fail-on-cache-miss": True}, False)
    check(".github/actions/zsh", {"version": "any"}, False)


@pytest.mark.feature("protected-execution-artifact-cache")
def test_transfers_recipe_round_trips_bytes_through_native_actions() -> None:
    contract = candidate_contract()
    assert is_candidate(contract)
    steps = contract["jobs"]["execute_transfers"]["steps"]
    assert [step["uses"] for step in steps if "uses" in step] == [
        "actions/checkout@v4",
        "actions/checkout@v4",
        "./protected/.github/actions/retry-upload",
        "./protected/.github/actions/retry-download",
        "./protected/.github/actions/pattern-download",
        DOWNLOAD,
        "./protected/.github/actions/retry-cache",
        SAVE,
        "./protected/.github/actions/retry-cache",
        UPLOAD,
    ]
    assert _transfers(contract, "./protected/.github/actions/retry-upload")["with"] == {
        "name": "executor-transfer",
        "path": "source/transfer",
        "retention-days": 1,
        "include-hidden-files": True,
        "if-no-files-found": "error",
    }
    assert _transfers(contract, "./protected/.github/actions/retry-download")["with"] == {
        "name": "executor-transfer",
        "path": "source/received",
    }
    assert _transfers(contract, "./protected/.github/actions/pattern-download")["with"] == {
        "pattern": "executor-transfer",
        "path": "source/patterned",
        "separate": True,
    }
    assert _transfers(contract, DOWNLOAD)["with"] == {
        "pattern": "executor-transfer",
        "path": "source/native",
        "merge-multiple": True,
    }
    assert [
        step["with"] for step in steps if step.get("uses") in ("./protected/.github/actions/retry-cache", SAVE)
    ] == [
        {"key": TRANSFER, "path": "source/cache", "fail-on-cache-miss": False},
        {"key": TRANSFER, "path": "source/cache"},
        {"key": TRANSFER, "path": "source/cache", "fail-on-cache-miss": True},
    ]
    assert (
        _index(steps, "tee transfer/payload transfer/.hidden")
        < _index(steps, "./protected/.github/actions/retry-upload")
        < _index(steps, "rm -rf cache")
        < _index(steps, "cmp transfer/.hidden received/.hidden")
        < _index(steps, '-c "$COMMAND"')
        < _index(steps, UPLOAD)
    )
    assert steps[-1] == {
        "uses": UPLOAD,
        "with": {
            "name": "executor-transfer-command",
            "path": "source/transfer",
            "retention-days": 1,
            "if-no-files-found": "warn",
            "overwrite": True,
        },
    }


@pytest.mark.feature("protected-execution-artifact-cache")
@pytest.mark.parametrize("plant", ["wrong_run", "dropped_retention", "broadened_save", "protected_destination"])
def test_transfers_recipe_plants_are_red(plant: str) -> None:
    contract = candidate_contract()
    identities = {
        "wrong_run": DOWNLOAD,
        "dropped_retention": "./protected/.github/actions/retry-upload",
        "broadened_save": SAVE,
        "protected_destination": "./protected/.github/actions/retry-download",
    }
    step = _transfers(contract, identities[plant])
    if plant == "wrong_run":
        step["with"]["run-id"] = "${{ github.event.workflow_run.id }}"
    elif plant == "dropped_retention":
        del step["with"]["retention-days"]
    elif plant == "broadened_save":
        step["if"] = "${{ always() }}"
    else:
        step["with"]["path"] = "protected/.github/actions"
    table = {
        f"{ci_runner_trust.EXECUTOR_FILE}/{name}": "light" if name == "admission" else "admitted"
        for name in contract["jobs"]
    }
    assert not is_candidate(contract)
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract})
    assert ci_runner_classes.check({ci_runner_trust.EXECUTOR_FILE: contract}, table, POLICY)
    assert not ci_branch_lanes.protected_executor(contract)
    if plant != "broadened_save":
        with pytest.raises(ValueError):
            check(identities[plant].removeprefix("./protected/"), step["with"], True)
