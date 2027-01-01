"""The session checks eleven landed close, tick, page and tool changes close on: each holds on the code as it is and
fails once its behaviour is taken back."""

from __future__ import annotations

import cProfile
import pstats
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.connectors import brain
from hooks.context import agent_class
from scripts import module_groups, process_launch_inventory
from scripts.codex_session.binding import BindingStore
from scripts.feature_checks import (
    docs_removed_module,
    doctrine_reload_light,
    ended_binding_busy,
    import_check_error,
    launch_scan_narrow,
    ledger_light_imports,
    lent_package_whole,
    loaded_modules,
    phone_status_panel,
    seat_class_rule_middle,
    shipped_file,
    step_profile_own_thread,
    support_file_close,
    turn_end_markers,
)
from scripts.swarm import fresh_proof, tests_only_proof
from scripts.swarm.lab_start_check import CannotTell
from scripts.targets import claude_target
from scripts.tick.step_profile import LISTS, StepProfile
from tests.feature_checks.test_landed_fix_checks import changed

pytestmark = pytest.mark.unit

LAST_WORDS = 'payload.get("last_assistant_message", "")'
DIRECT = "from hooks.context.brain_writer_hook import write_markers; write_markers"
MIDDLE = "- pattern: ... and $ORDER.lane == MASTER and ..."
ENDS = """- pattern-either:
              - pattern: $LEFT and $ORDER.lane == MASTER
              - pattern: $ORDER.lane == MASTER and $RIGHT"""


def holding(name: str, expected: Callable[[], bool]) -> Callable[[], bool]:
    """The check registered under this name, after it held on the code as it is."""
    check = fresh_proof.CHECKS[name]
    assert check is expected
    assert check() is True
    return check


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_support_file_check_fails_once_every_reader_has_to_run(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("support-file-closes-on-selection", support_file_close.selected)
    asked = "consumers if path in consumers else consumers.intersection(selected)"
    changed(monkeypatch, tests_only_proof, "_executed", asked, "consumers")
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_reload_check_fails_once_the_command_loads_the_canary(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("doctrine-reload-loads-no-canary", doctrine_reload_light.light)
    install = claude_target.installer()
    changed(monkeypatch, install, "_cmd_refresh_rules", "from scripts.doctrine.reload", "from scripts.doctrine.cli")
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_ended_row_check_fails_once_a_busy_claim_stops_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("ended-binding-busy-waits", ended_binding_busy.deferred)
    forget: Callable[..., int] = vars(BindingStore)["_forget"]

    def raising(bindings: BindingStore, slug: str, records: list[Any], *, defer_contended: bool = False) -> int:
        return forget(bindings, slug, records)

    monkeypatch.setattr(BindingStore, "_forget", raising)
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_package_check_fails_once_a_fresh_package_is_emptied(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("lent-package-keeps-names", lent_package_whole.whole)
    changed(monkeypatch, loaded_modules, "lent", "if package not in before:", "if False:")
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
@pytest.mark.parametrize("fault", ["panel", "roles", "class"])
def test_the_phone_check_fails_once_a_gap_or_the_class_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    check = holding("phone-status-panel-compact", phone_status_panel.compact)
    if fault == "class":
        monkeypatch.setattr(agent_class, "of_agent", lambda *_: "")
    else:
        style, rule = phone_status_panel.STYLE.read_text(), ".sw-capacity, .sw-roles { row-gap"
        assert style.count(rule) == 1
        kept = ".sw-roles" if fault == "panel" else ".sw-capacity"
        (tmp_path / "ledger.css").write_text(style.replace(rule, f"{kept} {{ row-gap"))
        monkeypatch.setattr(phone_status_panel, "STYLE", tmp_path / "ledger.css")
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_step_profile_check_fails_once_every_thread_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("step-profile-own-thread", step_profile_own_thread.own)
    profiler = cProfile.Profile()

    def run(_: StepProfile, function: Callable[..., Any], *args: Any) -> Any:
        return profiler.runcall(function, *args)

    def record(_: StepProfile) -> dict[str, Any]:
        rows = pstats.Stats(profiler).get_stats_profile().func_profiles.items()
        return dict.fromkeys(LISTS, [f"({name}) calls={row.ncalls} " for name, row in rows])

    monkeypatch.setattr(StepProfile, "run", run)
    monkeypatch.setattr(StepProfile, "record", record)
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
@pytest.mark.parametrize("fault", ["session", "helper", "writer off"])
def test_the_turn_end_check_fails_once_markers_pass_the_connector_by(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    check = holding("turn-end-markers-by-connector", turn_end_markers.through_connector)
    if fault == "session":
        through = f'connectors.stop(session_id, payload.get("cwd", ""), transcript_path, {LAST_WORDS})'
        changed(monkeypatch, hook_manager, "on_stop", through, f"{DIRECT}(session_id, transcript_path, {LAST_WORDS})")
    elif fault == "helper":
        through = 'connectors.stop(agent_id, payload.get("cwd", ""), transcript_path, last_msg)'
        changed(
            monkeypatch, hook_manager, "on_subagent_stop", through, f"{DIRECT}(agent_id, transcript_path, last_msg)"
        )
    else:
        changed(monkeypatch, brain, "ending", 'if connector_settings()["BRAIN_WRITER_ENABLED"] else None', "")
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
@pytest.mark.parametrize(
    ("old", "new"),
    [(r"\nstderr:\n{stderr}", ""), ('redact(done.stderr, mode="strict")', "done.stderr")],
    ids=["error lost", "secret shown"],
)
def test_the_import_check_fails_once_the_error_is_lost_or_a_secret_shows(
    monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    check = holding("import-check-names-error", import_check_error.shown)
    changed(monkeypatch, ledger_light_imports, "fresh", old, new)
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_docs_check_fails_once_a_push_may_leave_a_removed_name(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("docs-name-removed-module", docs_removed_module.refused)
    changed(monkeypatch, module_groups, "main", 'name_faults(committed(root, "HEAD"))', "list[str]()")
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_rule_check_fails_once_the_rule_sees_only_the_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("seat-class-rule-middle-condition", seat_class_rule_middle.found)
    rule = seat_class_rule_middle.rule_text()
    assert rule.count(MIDDLE) == 1
    monkeypatch.setattr(seat_class_rule_middle, "rule_text", lambda: rule.replace(MIDDLE, ENDS))
    assert check() is False


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_rule_is_read_from_the_history_of_a_build_without_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    history, rule = tmp_path / "history", seat_class_rule_middle.rule_text()
    (history / seat_class_rule_middle.RULE).parent.mkdir(parents=True)
    (history / seat_class_rule_middle.RULE).write_text(rule)
    author = ("-c", "user.name=probe", "-c", "user.email=probe@example.com", "-c", "commit.gpgsign=false")
    for command in (("init", "-q"), ("add", "-A"), (*author, "commit", "-q", "-m", "probe")):
        subprocess.run(["git", *command], cwd=history, check=True, timeout=30)
    (history / seat_class_rule_middle.RULE).unlink()
    running = fresh_proof.Runtime("github.com/o/r", "HEAD", 1, history)
    monkeypatch.setattr(shipped_file, "ROOT", tmp_path)
    monkeypatch.setattr(fresh_proof, "runtime", lambda: running)
    assert seat_class_rule_middle.rule_text() == rule
    monkeypatch.setattr(fresh_proof, "runtime", lambda: None)
    with pytest.raises(CannotTell, match="holds no copy"):
        seat_class_rule_middle.found()


@pytest.mark.feature("landed-close-tick-page-tool-checks")
def test_the_launch_check_fails_once_every_file_is_searched_for_a_recorder(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("launch-scan-one-file", launch_scan_narrow.narrow)
    started = process_launch_inventory.Starts.__init__

    def always(starts: process_launch_inventory.Starts, path: str, may_detach: bool) -> None:
        started(starts, path, True)

    monkeypatch.setattr(process_launch_inventory.Starts, "__init__", always)
    assert check() is False
