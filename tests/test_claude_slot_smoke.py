import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.lifecycle import reinstall
from scripts import claude_slot_smoke as smoke


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> Mock:
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "6 passed, 0 failed", ""))
    monkeypatch.setattr(smoke.subprocess, "run", run)
    return run


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(reinstall, "send_notice", lambda notify, text: notices.append((notify, text)))
    return notices


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_the_sweep_runs_the_smoke_once_for_each_change_and_a_red_run_sends_one_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ran: Mock, sent: list[tuple[str, str]]
) -> None:
    state, change = tmp_path / "slot-smoke.json", ["one 2.1.358"]
    monkeypatch.setenv(smoke.NOTIFY_ENV, "master@rig")
    monkeypatch.setattr(smoke, "tested", lambda root: change[0])
    assert smoke.watch(tmp_path, state) == 0
    assert smoke.watch(tmp_path, state) is None
    assert ran.call_count == 1 and sent == []
    change[0] = "one 2.1.359"
    ran.return_value = subprocess.CompletedProcess([], 1, "[FAIL] 2 a start from inside", "")
    assert smoke.watch(tmp_path, state) == 1
    assert smoke.watch(tmp_path, state) is None
    [(address, text)] = sent
    assert address == "master@rig" and "one 2.1.359" in text and "[FAIL] 2" in text
    assert json.loads(state.read_text())["exit"] == 1


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_smoke_that_never_ends_is_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ran: Mock, sent: list[tuple[str, str]]
) -> None:
    monkeypatch.setenv(smoke.NOTIFY_ENV, "master@rig")
    monkeypatch.setattr(smoke, "tested", lambda root: "one 2.1.358")
    ran.side_effect = subprocess.TimeoutExpired("smoke", smoke.RUN_S)
    assert smoke.watch(tmp_path, tmp_path / "slot-smoke.json") == 1
    assert len(sent) == 1


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_no_live_session_starts_by_itself_without_an_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ran: Mock
) -> None:
    monkeypatch.delenv(smoke.NOTIFY_ENV, raising=False)
    assert smoke.watch(tmp_path, tmp_path / "slot-smoke.json") is None
    ran.assert_not_called()


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_the_tested_name_changes_with_the_watched_files_and_the_claude_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ran: Mock
) -> None:
    ran.return_value = subprocess.CompletedProcess([], 0, "abc\n", "")
    for version in ("2.1.358", "2.1.359"):
        (tmp_path / version).touch()
    monkeypatch.setattr(smoke, "installed", lambda: tmp_path / "2.1.358")
    assert smoke.tested(tmp_path) == "abc 2.1.358"
    monkeypatch.setattr(smoke, "installed", lambda: tmp_path / "2.1.359")
    assert smoke.tested(tmp_path) == "abc 2.1.359"
    assert ran.call_args.args[0][-len(smoke.WATCHED) :] == list(smoke.WATCHED)
    assert all((Path(smoke.__file__).resolve().parents[1] / path).exists() for path in smoke.WATCHED)


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_the_tested_name_is_the_last_commit_of_the_checkout_even_without_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ran: Mock
) -> None:
    ran.return_value = subprocess.CompletedProcess([], 0, "abc\n", "")
    monkeypatch.setattr(smoke, "installed", lambda: None)
    assert smoke.tested(tmp_path) == "abc no claude"
    ran.assert_called_once_with(
        ["git", "log", "-1", "--format=%H", "--", *smoke.WATCHED],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_the_sweep_starts_the_smoke_of_its_checkout_and_keeps_what_it_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ran: Mock, sent: list[tuple[str, str]]
) -> None:
    state, named = tmp_path / "slot-smoke.json", Mock(return_value="one 2.1.358")
    monkeypatch.setenv(smoke.NOTIFY_ENV, "master@rig")
    monkeypatch.setattr(smoke, "tested", named)
    printed = "x" * 3100
    ran.return_value = subprocess.CompletedProcess([], 1, f"{printed}\n", "")
    assert smoke.watch(tmp_path, state) == 1
    named.assert_called_once_with(tmp_path)
    ran.assert_called_once_with(
        [sys.executable, "-m", "scripts.claude_slot_smoke"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=smoke.RUN_S,
        check=False,
    )
    assert json.loads(state.read_text()) == {"tested": "one 2.1.358", "exit": 1, "printed": printed}
    red = "The live smoke test of the claude ai slots is red on one 2.1.358:\n"
    assert sent == [("master@rig", red + "x" * 3000)]


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_report_line_joins_what_was_printed_and_ends_after_three_hundred_characters() -> None:
    assert smoke.told("one\n\n[agenti] slot=1\ntwo\n") == "one two"
    assert smoke.told("ab " * 200) == ("ab " * 200)[:300]


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_an_answer_with_an_old_word_or_without_a_new_one_is_wrong() -> None:
    old, new = {"ALPHA": "wold"}, {"ALPHA": "wnew"}
    assert smoke.answered((0, "wnew"), new, old) == ""
    assert "old words ['ALPHA']" in smoke.answered((0, "wnew wold"), new, old)
    assert "missing ['ALPHA']" in smoke.answered((0, "nothing"), new, old)
    assert "exit 3" in smoke.answered((3, "wnew"), new, old)


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_report_line_hides_the_account() -> None:
    printed = (
        "[agenti] account=operatoratexample_com slot=1\nrefused account=operatoratexample_com operator@example.com"
    )
    assert smoke.told(printed) == "refused … …"


@pytest.mark.wall_clock
@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_report_line_with_a_long_word_hides_the_account_in_linear_time() -> None:
    assert smoke.told("to a@example.com-b@example.org, a@example.com.account=b") == "to …, …"
    started = time.perf_counter()
    assert smoke.told(f"to operator@example.com-x and a.b+c@example.com {'a' * 40_000}").startswith("to … and … aaa")
    assert time.perf_counter() - started < 1
