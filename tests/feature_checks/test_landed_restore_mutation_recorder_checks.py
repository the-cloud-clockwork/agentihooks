"""The session checks a landed restore, mutation copy and recorder repair close on: each holds on the code as it is and
fails once its behaviour is taken back."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from hooks.mcp import _library, doctrine
from scripts.ci_mutation import runner
from scripts.feature_checks import (
    dashboard_checker_imports,
    mutation_copy_chart,
    recorder_doctrine_caller,
    restored_store_copies,
    shipped_file,
)
from scripts.swarm_v2 import backup_jetstream
from tests.feature_checks.test_landed_close_tick_page_tool_checks import holding
from tests.feature_checks.test_landed_fix_checks import changed

pytestmark = pytest.mark.unit


@pytest.mark.feature("landed-restore-mutation-recorder-checks")
@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("_restored", "duplicate_window=0,", "duplicate_window=0.1,"),
        ("_restored", "if created.config.duplicate_window not in (None, 0):", "if False:"),
        ("_Flow", "await asyncio.sleep(0)", "await asyncio.sleep(0.3)"),
        ("canonical", "if not key.startswith(EXPECTATION)", 'if not key.startswith("Nats-")'),
    ],
    ids=["window kept", "refusal gone", "pause between", "id left out"],
)
def test_the_restore_check_fails_once_repeated_ids_wait_or_a_window_passes(
    monkeypatch: pytest.MonkeyPatch, name: str, old: str, new: str
) -> None:
    check = holding("restore-repeated-ids-at-once", restored_store_copies.repeated)
    changed(monkeypatch, backup_jetstream, name, old, new)
    assert check() is False


@pytest.mark.feature("landed-restore-mutation-recorder-checks")
def test_the_restore_check_holds_while_another_thread_sleeps_beside_the_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    played, slept = restored_store_copies._played, list[float]()

    async def asleep() -> float:
        began = time.monotonic()
        await asyncio.sleep(0.05)
        return time.monotonic() - began

    def beside(stand_in: restored_store_copies._Server, parts: dict[str, bytes]) -> str:
        with ThreadPoolExecutor(1) as other:
            slept.append(other.submit(asyncio.run, asleep()).result())
        return played(stand_in, parts)

    monkeypatch.setattr(restored_store_copies, "_played", beside)
    assert restored_store_copies.repeated() is True
    assert min(slept) > 0.04


@pytest.mark.feature("landed-restore-mutation-recorder-checks")
def test_the_mutation_copy_check_fails_once_the_chart_templates_stay_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    check = holding("mutation-copy-holds-chart", mutation_copy_chart.held)
    monkeypatch.setattr(runner, "COPIED", tuple(name for name in runner.COPIED if not name.endswith("/templates")))
    assert check() is False


@pytest.mark.feature("landed-restore-mutation-recorder-checks")
def test_the_recorder_check_fails_once_the_environment_object_is_asked_for_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = holding("recorder-and-doctrine-caller", recorder_doctrine_caller.both)
    text, condition = shipped_file.kept(recorder_doctrine_caller.RECORDER), " or environment is os.environ"
    assert text.count(condition) == 1
    monkeypatch.setattr(shipped_file, "kept", lambda _: text.replace(condition, ""))
    assert check() is False


@pytest.mark.feature("landed-restore-mutation-recorder-checks")
def test_the_recorder_check_fails_once_the_doctrine_tools_keep_an_earlier_answerer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = holding("recorder-and-doctrine-caller", recorder_doctrine_caller.both)
    monkeypatch.setattr(doctrine, "caller_root", _library.caller_root, raising=False)
    changed(monkeypatch, doctrine, "_home", "_library.caller_root()", "caller_root()")
    assert check() is False


@pytest.mark.feature("landed-restore-mutation-recorder-checks")
@pytest.mark.parametrize(
    ("path", "pin"),
    [
        (dashboard_checker_imports.WORKFLOW, " tree-sitter-bash==0.25.1;"),
        (dashboard_checker_imports.LOCK, "tree-sitter-bash==0.25.1\n"),
    ],
    ids=["not installed", "not locked"],
)
def test_the_dashboard_checker_check_fails_once_the_bash_parser_is_gone(
    monkeypatch: pytest.MonkeyPatch, path: str, pin: str
) -> None:
    check = holding("dashboard-checker-bash-parser", dashboard_checker_imports.holds)
    kept = shipped_file.kept
    assert kept(path).count(pin) == 1
    monkeypatch.setattr(
        shipped_file, "kept", lambda asked: kept(asked).replace(pin, ";") if asked == path else kept(asked)
    )
    assert check() is False
