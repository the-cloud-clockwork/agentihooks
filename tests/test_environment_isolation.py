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
    assert os.getenv("PUT_BACK_ADDED") is None
    assert os.getenv("PUT_BACK_CHANGED") == "kept"
    assert os.getenv("PUT_BACK_REMOVED") == "kept"


def test_3_sets_a_name_already_left(monkeypatch):
    os.environ["PUT_BACK_PATCHED"] = "left"
    monkeypatch.setenv("PUT_BACK_PATCHED", "test")


def test_4_does_not_see_it():
    assert os.getenv("PUT_BACK_PATCHED") is None


class TestOnPurpose:
    @classmethod
    def setup_class(cls):
        cls.patch = pytest.MonkeyPatch()
        cls.patch.setenv("PUT_BACK_CLASS", "class")

    @classmethod
    def teardown_class(cls):
        cls.patch.undo()

    def test_5_has_the_class_setting(self):
        assert os.getenv("PUT_BACK_CLASS") == "class"

    def test_6_still_has_it(self):
        assert os.getenv("PUT_BACK_CLASS") == "class"


def test_7_is_past_the_class():
    assert os.getenv("PUT_BACK_CLASS") is None


@pytest.fixture
def leaving_fixture():
    os.environ["PUT_BACK_FIXTURE"] = "left"


def test_8_asks_for_the_leaving_fixture_first(leaving_fixture, monkeypatch):
    assert os.getenv("PUT_BACK_FIXTURE") == "left"


def test_9_does_not_see_what_the_fixture_left():
    assert os.getenv("PUT_BACK_FIXTURE") is None
"""


@pytest.mark.feature("test-environment-put-back")
def test_a_setting_left_by_one_test_never_reaches_the_next(tmp_path: Path) -> None:
    planted = tmp_path / "test_in_order.py"
    planted.write_text(IN_ORDER)
    options = ["-v", "-p", "no:xdist", "-p", "no:cacheprovider", "-p", "tests.conftest", "--rootdir", str(ROOT)]
    run = subprocess.run(
        [sys.executable, "-m", "pytest", *options, str(planted)],
        cwd=ROOT,
        env={**os.environ, "PYTEST_ADDOPTS": "", "PUT_BACK_CHANGED": "kept", "PUT_BACK_REMOVED": "kept"},
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]
    assert run.stdout.count(" PASSED") == 9, run.stdout[-4000:]


OPENS_THE_CLIENT = """
import os

from scripts.swarm import store


def test_1_patches_the_factory(monkeypatch):
    monkeypatch.setattr(store, "_pooled_client", lambda pid: "patched")
    assert store._pooled_client(os.getpid()) == "patched"


def test_2_opens_the_client():
    assert store._pooled_client(os.getpid()) is store._pooled_client(os.getpid())
    assert store._pooled_client.cache_info().currsize == 1
"""
READS_THE_CLIENT = """
import pytest

from scripts.swarm import store


@pytest.fixture(scope="module")
def kept():
    return store._pooled_client.cache_info().currsize


def test_3_gets_a_fixture_set_up_before_its_own(kept):
    assert kept == 0
"""


@pytest.mark.feature("test-store-client-dropped")
def test_a_module_fixture_never_gets_the_store_client_of_the_test_before_it(tmp_path: Path) -> None:
    planted = [tmp_path / "test_first.py", tmp_path / "test_second.py"]
    for path, text in zip(planted, (OPENS_THE_CLIENT, READS_THE_CLIENT), strict=True):
        path.write_text(text)
    options = ["-v", "-p", "no:xdist", "-p", "no:cacheprovider", "-p", "tests.conftest", "--rootdir", str(ROOT)]
    run = subprocess.run(
        [sys.executable, "-m", "pytest", *options, *map(str, planted)],
        cwd=ROOT,
        env={**os.environ, "PYTEST_ADDOPTS": ""},
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]
    assert run.stdout.count(" PASSED") == 3, run.stdout[-4000:]
