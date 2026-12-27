import subprocess
import sys
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import operator_words
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
FEATURE = "launch-text-of-agents-not-his"


@pytest.mark.feature("launch-text-of-agents-not-his")
def test_the_registered_check_holds_on_the_installed_hooks() -> None:
    check = fresh_proof.CHECKS[FEATURE]
    probe = import_module("scripts.feature_checks.launch_text_left_out")
    assert check is probe.left_out
    assert check() is True


@pytest.mark.feature("launch-text-of-agents-not-his")
@pytest.mark.parametrize("filed_launch", [1, 2])
def test_the_check_refuses_either_launch_being_filed(monkeypatch: pytest.MonkeyPatch, filed_launch: int) -> None:
    probe = import_module("scripts.feature_checks.launch_text_left_out")
    original = hook_manager._operator_words
    launches = 0

    def files_launch(payload: dict[str, Any]) -> bool:
        nonlocal launches
        heard = original(payload)
        if payload["prompt"] == probe.LAUNCH:
            launches += 1
            if launches == filed_launch:
                operator_words.record(probe.NAME, probe.LAUNCH)
        return heard

    monkeypatch.setattr(hook_manager, "_operator_words", files_launch)
    assert probe.left_out() is False


@pytest.mark.feature("launch-text-of-agents-not-his")
def test_the_check_refuses_partial_operator_text(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = import_module("scripts.feature_checks.launch_text_left_out")
    original = operator_words.record

    def truncates(name: str, words: str, *args: Any, **kwargs: Any) -> Any:
        return original(name, words.splitlines()[0], *args, **kwargs)

    monkeypatch.setattr(operator_words, "record", truncates)
    assert probe.left_out() is False


@pytest.mark.feature("launch-text-of-agents-not-his")
def test_the_check_refuses_missing_operator_text(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = import_module("scripts.feature_checks.launch_text_left_out")
    original = hook_manager._operator_words

    def loses_words(payload: dict[str, Any]) -> bool:
        return False if payload["prompt"] == probe.HIS else original(payload)

    monkeypatch.setattr(hook_manager, "_operator_words", loses_words)
    assert probe.left_out() is False


@pytest.mark.feature("launch-text-of-agents-not-his")
@pytest.mark.parametrize(
    ("revision", "expected"),
    [
        ("5a1c0ab27255027311225ff95a94ad5d9064a540", False),
        ("32d58e6e91d879e3c35bdf281cf0034b16fbd5be", True),
    ],
)
def test_the_identical_check_is_red_before_the_correction_and_green_after(revision: str, expected: bool) -> None:
    root = Path(__file__).resolve().parents[2]
    source = subprocess.run(
        ["git", "show", f"{revision}:hooks/context/operator_words.py"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; "
            "from hooks.context import operator_words; "
            "from scripts.feature_checks.launch_text_left_out import left_out; "
            "exec(compile(sys.stdin.read(), sys.argv[1], 'exec'), operator_words.__dict__); "
            "print(left_out())",
            revision,
        ],
        cwd=root,
        input=source,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert result.stdout.strip() == str(expected), result.stderr
