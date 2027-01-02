"""The fresh session checks of landed fixes that waited without one: each holds, and fails once its fix is taken back."""

import inspect
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import (
    bundle_dependencies,
    hive_pod_default,
    lab_worker_memory,
    live_proof_handoff,
    long_wait_setting,
    merge_budget_comparisons,
    protected_grader_quick_authority,
)
from scripts.swarm import fresh_proof

REGISTERED: dict[str, Callable[[], bool]] = {
    "hive-pods-told-apart-by-default": hive_pod_default.told_apart,
    "bundle-dependency-calls-bounded": bundle_dependencies.bounded,
    "bundle-image-gws-kept": bundle_dependencies.gws_kept,
    "protected-grader-quick-authority": protected_grader_quick_authority.refused,
    "lab-unit-names-worker-memory": lab_worker_memory.named,
    "long-wait-gate-settable": long_wait_setting.settable,
    "merge-budget-without-float-equality": merge_budget_comparisons.close,
    "live-proof-kept-through-handoff": live_proof_handoff.kept,
}
IMAGE = "if pathlib.Path('/usr/local/libexec/gws').is_file():\n  raise SystemExit('the image carries gws; raise it')\n"
DOWNLOAD = "urllib.request.urlopen('https://github.com/probe/gws')\n"
OVERWRITE = "(pathlib.Path.home() / 'gws').write_text('plain')\n"
GWS = f"import pathlib, subprocess, urllib.request\n{IMAGE}{DOWNLOAD}"
CLIENT = "import subprocess, sys\nsys.exit(subprocess.run(['gws', '--version'], timeout=3).returncode)\n"


def holds(name: str) -> bool:
    assert fresh_proof.CHECKS[name] is REGISTERED[name]
    return REGISTERED[name]()


def with_gws(root: Path, install: str = GWS, check: str = CLIENT) -> dict[str, Any]:
    """Add the gws dependency with these two scripts to the bundle's list."""
    root.mkdir(exist_ok=True)
    manifest = root / "deps.json"
    declared = json.loads(manifest.read_text())["deps"] if manifest.is_file() else []
    row = {"id": "gws", "kind": "pip", "check": ["python3", "-c", check], "install": ["python3", "-c", install]}
    manifest.write_text(json.dumps({"deps": [*declared, row]}))
    return {"bundle": {"path": str(root)}}


def loaded(monkeypatch: pytest.MonkeyPatch, state: dict[str, Any]) -> None:
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)


@pytest.mark.feature("hive-pods-told-apart-by-default")
def test_the_pod_check_fails_once_an_unset_machine_names_no_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import pod_identity

    assert holds("hive-pods-told-apart-by-default")

    def asked(environ: Mapping[str, str]) -> bool:
        return environ.get(pod_identity.SETTING, "") == "true"

    monkeypatch.setattr(pod_identity, "enabled", asked)
    assert not holds("hive-pods-told-apart-by-default")


@pytest.mark.feature("bundle-dependency-calls-bounded")
@pytest.mark.parametrize(
    ("limit", "expected"),
    [(", timeout=8", True), (", timeout=30", False), (", timeout=10", False), (", timeout=None", False), ("", False)],
    ids=["under", "kubectl before", "at the limit", "none named", "no limit"],
)
def test_the_dependency_check_fails_once_a_client_call_outlasts_the_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, expected: bool
) -> None:
    script = f"import subprocess\nsubprocess.check_output(['kubectl', 'version']{limit})\n"
    loaded(monkeypatch, with_gws(tmp_path / "bundle", check=script))
    assert holds("bundle-dependency-calls-bounded") is expected


@pytest.mark.feature("bundle-dependency-calls-bounded")
def test_the_dependency_check_fails_on_a_bundle_without_a_client_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded(monkeypatch, {"bundle": {"path": str(tmp_path)}})
    assert not holds("bundle-dependency-calls-bounded")
    (tmp_path / "deps.json").write_text(json.dumps({"deps": []}))
    assert not holds("bundle-dependency-calls-bounded")


@pytest.mark.feature("bundle-image-gws-kept")
def test_the_gws_check_fails_on_a_bundle_without_gws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loaded(monkeypatch, {"bundle": {"path": str(tmp_path)}})
    assert not holds("bundle-image-gws-kept")
    (tmp_path / "deps.json").write_text(json.dumps({"deps": []}))
    assert not holds("bundle-image-gws-kept")


@pytest.mark.feature("bundle-image-gws-kept")
@pytest.mark.parametrize(
    ("install", "expected"),
    [
        (GWS, True),
        (GWS.replace(IMAGE, ""), False),
        (GWS.replace(IMAGE, OVERWRITE + IMAGE), False),
        (GWS.replace(DOWNLOAD, ""), False),
        (GWS.replace("carries gws; ", "carries gws\\n"), False),
    ],
    ids=["left alone", "the image unread", "the home written", "never installed", "two lines"],
)
def test_the_gws_check_fails_once_the_install_forgets_the_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, install: str, expected: bool
) -> None:
    loaded(monkeypatch, with_gws(tmp_path / "bundle", install))
    assert holds("bundle-image-gws-kept") is expected


@pytest.mark.feature("protected-grader-quick-authority")
def test_the_grader_check_fails_once_a_dropped_quick_read_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import gate_protected

    assert holds("protected-grader-quick-authority")
    judged: Callable[..., list[str]] = vars(gate_protected)["_lab_problems"]
    held = "if LAB_AUTHORITY_JOB in str(reviewed).lower():"
    source = dedent(inspect.getsource(judged))
    assert source.count(held) == 1
    namespace: dict[str, Any] = dict(vars(gate_protected))
    exec(compile(source.replace(held, "if False:"), "<grader-before>", "exec"), namespace)
    monkeypatch.setattr(gate_protected, "_lab_problems", namespace["_lab_problems"])
    assert not holds("protected-grader-quick-authority")


@pytest.mark.feature("lab-unit-names-worker-memory")
@pytest.mark.parametrize("fault", ["worker unnamed", "unit inherits the worker"])
def test_the_lab_check_fails_once_a_unit_hides_or_takes_the_memory_of_its_worker(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.ci_lab import executors, worker_memory

    assert holds("lab-unit-names-worker-memory")
    if fault == "worker unnamed":
        monkeypatch.setattr(worker_memory, "report", lambda: {"worker_process": {}})
    else:
        monkeypatch.setattr(executors, "take_peak", lambda: 1024**3)
    assert not observed("lab-unit-names-worker-memory")


def observed(name: str) -> bool:
    """What a session start records of the check, where a check that raises did not pass."""
    answer: Callable[[str], bool] = vars(fresh_proof)["_observe"]
    return answer(name)


@pytest.mark.feature("long-wait-gate-settable")
@pytest.mark.parametrize("fault", ["command", "default"])
def test_the_long_wait_check_fails_once_the_command_or_the_default_is_gone(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.gates import catalog
    from scripts.swarm import cli

    assert holds("long-wait-gate-settable")
    if fault == "command":
        monkeypatch.delitem(vars(cli)["GATE_KEYS"], "long-wait-gate")
    else:
        gates = {**catalog.defaults(), "long-wait": "observe"}
        monkeypatch.setattr(catalog, "defaults", lambda: gates)
    assert not observed("long-wait-gate-settable")


@pytest.mark.feature("merge-budget-without-float-equality")
@pytest.mark.parametrize(
    ("close", "equal"),
    [
        ("isclose(top, 60.0)", "top == 60.0"),
        ("capped = budgets.live_budget(walls, top)", "capped = budgets.live_budget(walls, top) == top"),
        ("isclose(uncapped, 1050.0)", "budgets.live_budget(walls) == 1050.0"),
        ("if round_index == 0 and visited:", "if seconds == 0.0 and visited:"),
    ],
    ids=["top", "capped", "uncapped", "first round"],
)
def test_the_merge_budget_check_fails_on_each_comparison_sonar_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, close: str, equal: str
) -> None:
    from scripts.feature_checks import merge_pass_budget

    assert holds("merge-budget-without-float-equality")
    source = Path(merge_pass_budget.__file__).read_text()
    assert source.count(close) == 1
    before = tmp_path / "merge_pass_budget.py"
    before.write_text(source.replace(close, equal))
    monkeypatch.setattr(merge_pass_budget, "__file__", str(before))
    assert not holds("merge-budget-without-float-equality")


@pytest.mark.feature("live-proof-kept-through-handoff")
@pytest.mark.parametrize("fault", ["mark lost", "repair hidden"])
def test_the_live_proof_check_fails_once_a_handoff_loses_the_mark_or_hides_a_repair(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.swarm import live_proof

    assert holds("live-proof-kept-through-handoff")
    declared = live_proof.declare

    def handed(ledger: Any, slug: str, agent: Any, task: dict[str, Any], requested: str) -> dict[str, Any]:
        if fault == "repair hidden":
            return declared(ledger, slug, agent, {**task, "awaiting": ""}, requested or "slave-2")
        return {**task, "state": "open", "claimed_by": ""}

    monkeypatch.setattr(live_proof, "declare", handed)
    assert not observed("live-proof-kept-through-handoff")
