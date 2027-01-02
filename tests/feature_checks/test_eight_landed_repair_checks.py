"""The session checks ten landed repairs close on: each holds on the code as it is, prints nothing and fails once its
repair is taken back."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from textwrap import dedent
from types import ModuleType
from typing import Any

import pytest

from scripts import ci_gate_wait, ci_wall_clock, deps_preflight, swarm_dev_images
from scripts.ci_lab import grade_coverage, venvs
from scripts.ci_prepush import type_proof
from scripts.feature_checks import (
    gate_wait_outlives_pause,
    hive_chart_by_hand,
    install_one_dependency_check,
    lab_closed_grade_reports,
    lab_env_brain_package,
    landing_proof_on_dev,
    order_waiting_verdict,
    prepush_processor_time,
    seat_brief_page_bytes,
    shipped_file,
    status_placement_once,
)
from scripts.gates import first_read
from scripts.swarm import fresh_proof, lab_start_check, swarm_priority
from scripts.swarm.health import order_check, order_waiting

pytestmark = pytest.mark.unit

ASKED_AGAIN = "(subprocess.SubprocessError, ValueError, KeyError)"


def _rewritten(patch: pytest.MonkeyPatch, module: ModuleType, name: str, now: str, before: str) -> None:
    """Give the module its function with this text as it stood before the repair."""
    source = dedent(inspect.getsource(getattr(module, name)))
    assert source.count(now) == 1
    defined: dict[str, Any] = {}
    exec(compile(source.replace(now, before), f"<{name} before its repair>", "exec"), vars(module), defined)
    patch.setattr(module, name, defined[name])


def _names_no_processor_time(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(ci_wall_clock, "PROCESSOR_CLOCKS", set[str]())


def _names_measured_growth(patch: pytest.MonkeyPatch) -> None:
    def every(values: list[int]) -> bool:
        return len(values) > 1

    patch.setattr(ci_wall_clock, "fixed_processor", every)


def _dev_run_proves_a_branch(patch: pytest.MonkeyPatch) -> None:
    _rewritten(
        patch, type_proof, "newest", 'if proof == "landing" and suite["branch"] == {"name": "dev"}:', "if False:"
    )


def _last_chart_out_of_sight_counts(patch: pytest.MonkeyPatch) -> None:
    _rewritten(patch, swarm_dev_images, "publish_asked_hive", "last and last.commit not in history or ", "")


def _asked_chart_waits_three_hours(patch: pytest.MonkeyPatch) -> None:
    _rewritten(patch, swarm_dev_images, "publish_asked_hive", "window=timedelta()", "window=HIVE_WINDOW")


def _closed_grade_names_nothing(patch: pytest.MonkeyPatch) -> None:
    now = "    prefix = f"
    _rewritten(patch, grade_coverage, "reports", now, f"    if state.superseded:\n        return []\n{now}")


def _page_of_the_longest_line(patch: pytest.MonkeyPatch) -> None:
    def longest(content: str) -> int:
        longest_line = max(len(line.encode()) + 1 for line in content.splitlines())
        return max(1, seat_brief_page_bytes.TOKENS * first_read.CODEX_BYTES_PER_TOKEN * 3 // 4 // longest_line)

    patch.setattr(first_read, "page_lines", longest)


def _page_of_characters(patch: pytest.MonkeyPatch) -> None:
    _rewritten(patch, first_read, "page_lines", "len(line.encode())", "len(line)")


def _each_harness_checks(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(deps_preflight, "one_install", nullcontext)


def _unreadable_answer_ends_the_wait(patch: pytest.MonkeyPatch) -> None:
    _rewritten(patch, ci_gate_wait, "wait", ASKED_AGAIN, "subprocess.SubprocessError")


def _refused_read_ends_the_wait(patch: pytest.MonkeyPatch) -> None:
    _rewritten(patch, ci_gate_wait, "wait", ASKED_AGAIN, "(ValueError, KeyError)")


def _environment_without_the_brain(patch: pytest.MonkeyPatch) -> None:
    _rewritten(patch, venvs, "_sync", "if (tree / BRAIN_LOCK).is_file():", "if False:")


def _lock_plays_no_part(patch: pytest.MonkeyPatch) -> None:
    def digest_alone(digest: str, _tree: Path) -> str:
        return digest

    patch.setattr(venvs, "environment_key", digest_alone)


def _report_reads_twice(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(swarm_priority, "showing", nullcontext)


def _claimed_sister_hides_the_order(patch: pytest.MonkeyPatch) -> None:
    read = order_check.read

    def quiet(doc: dict[str, Any], fix: str, slug: str = "") -> list[dict[str, Any]]:
        return [entry for entry in read(doc, fix, slug) if not entry["busy"]]

    patch.setattr(order_check, "read", quiet)


def _finding_without_the_verdict(patch: pytest.MonkeyPatch) -> None:
    _rewritten(patch, order_waiting, "observe", 'task["verdict"]', '"waiting"')


@pytest.mark.feature("eight-landed-repair-checks")
@pytest.mark.parametrize(
    ("name", "check", "taken_back"),
    [
        ("prepush-processor-time-limits", prepush_processor_time.named, _names_no_processor_time),
        ("prepush-processor-time-limits", prepush_processor_time.named, _names_measured_growth),
        ("landing-proof-on-dev", landing_proof_on_dev.closes, _dev_run_proves_a_branch),
        ("hive-chart-by-hand", hive_chart_by_hand.made, _last_chart_out_of_sight_counts),
        ("hive-chart-by-hand", hive_chart_by_hand.made, _asked_chart_waits_three_hours),
        ("lab-closed-grade-reports", lab_closed_grade_reports.linked, _closed_grade_names_nothing),
        ("seat-brief-page-bytes", seat_brief_page_bytes.sized, _page_of_the_longest_line),
        ("seat-brief-page-bytes", seat_brief_page_bytes.sized, _page_of_characters),
        ("install-one-dependency-check", install_one_dependency_check.once, _each_harness_checks),
        ("gate-wait-outlives-pause", gate_wait_outlives_pause.outlives, _unreadable_answer_ends_the_wait),
        ("gate-wait-outlives-pause", gate_wait_outlives_pause.outlives, _refused_read_ends_the_wait),
        ("lab-env-brain-package", lab_env_brain_package.carried, _environment_without_the_brain),
        ("lab-env-brain-package", lab_env_brain_package.carried, _lock_plays_no_part),
        ("status-reads-placement-once", status_placement_once.once, _report_reads_twice),
        ("order-waiting-names-verdict", order_waiting_verdict.carried, _claimed_sister_hides_the_order),
        ("order-waiting-names-verdict", order_waiting_verdict.carried, _finding_without_the_verdict),
    ],
)
def test_the_check_fails_once_its_repair_is_taken_back(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    check: Callable[[], bool],
    taken_back: Callable[[pytest.MonkeyPatch], None],
) -> None:
    assert fresh_proof.CHECKS[name] is check
    assert check() is True
    assert capsys.readouterr() == ("", "")
    taken_back(monkeypatch)
    assert check() is False


@pytest.mark.feature("eight-landed-repair-checks")
@pytest.mark.parametrize(
    "instead", ['"$TYPE" == success', '("$ON_DEV" == true || "$ON_DEV" == false)'], ids=["always", "never"]
)
def test_the_landing_check_follows_the_verdict_of_the_workflow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, instead: str
) -> None:
    now = '("$ON_DEV" == true || "$TYPE" == success)'
    text = shipped_file.kept(landing_proof_on_dev.WORKFLOW)
    assert text.count(now) == 1
    monkeypatch.setattr(shipped_file, "ROOT", tmp_path)
    monkeypatch.setattr(fresh_proof, "runtime", lambda: None)
    with pytest.raises(lab_start_check.CannotTell):
        landing_proof_on_dev.closes()
    workflow = tmp_path / landing_proof_on_dev.WORKFLOW
    workflow.parent.mkdir(parents=True)
    workflow.write_text(text.replace(now, instead))
    assert landing_proof_on_dev.closes() is False
