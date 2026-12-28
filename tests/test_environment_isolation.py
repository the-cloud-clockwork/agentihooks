"""A setting that a test leaves in the environment never reaches a later test of the same process."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IN_ORDER = """
import os

import pytest


def test_1_leaves_settings():
    os.environ["PUT_BACK_ADDED"] = "left"
    os.environ["PUT_BACK_CHANGED"] = "left"
    del os.environ["PUT_BACK_REMOVED"]


def test_2_sees_none_of_them():
    assert "PUT_BACK_ADDED" not in os.environ
    assert os.environ["PUT_BACK_CHANGED"] == "kept"
    assert os.environ["PUT_BACK_REMOVED"] == "kept"


def test_3_sets_a_name_already_left(monkeypatch):
    os.environ["PUT_BACK_PATCHED"] = "left"
    monkeypatch.setenv("PUT_BACK_PATCHED", "test")


def test_4_does_not_see_it():
    assert "PUT_BACK_PATCHED" not in os.environ


class TestOnPurpose:
    @classmethod
    def setup_class(cls):
        cls.patch = pytest.MonkeyPatch()
        cls.patch.setenv("PUT_BACK_CLASS", "class")

    @classmethod
    def teardown_class(cls):
        cls.patch.undo()

    def test_5_has_the_class_setting(self):
        assert os.environ["PUT_BACK_CLASS"] == "class"

    def test_6_still_has_it(self):
        assert os.environ["PUT_BACK_CLASS"] == "class"


def test_7_is_past_the_class():
    assert "PUT_BACK_CLASS" not in os.environ
"""


@pytest.mark.feature("test-environment-put-back")
def test_a_setting_left_by_one_test_never_reaches_the_next(tmp_path: Path) -> None:
    planted = tmp_path / "test_in_order.py"
    planted.write_text(IN_ORDER)
    options = ["-v", "-p", "no:xdist", "-p", "no:cacheprovider", "-p", "tests.conftest", "--rootdir", str(ROOT)]
    run = subprocess.run(
        [sys.executable, "-m", "pytest", *options, str(planted)],
        cwd=ROOT,
        env={**os.environ, "PUT_BACK_CHANGED": "kept", "PUT_BACK_REMOVED": "kept"},
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]
    assert run.stdout.count(" PASSED") == 7, run.stdout[-4000:]
