import os
import shutil
from pathlib import Path

import pytest

from scripts import dependency_environment
from scripts.feature_checks import stand_in_path

pytestmark = pytest.mark.unit


def test_a_session_finds_only_its_tool_and_leaves_nothing_behind() -> None:
    before = os.environ["PATH"], Path.home(), dependency_environment.SYSTEM_FOLDERS
    with stand_in_path.session("dead", "uvx") as (unwanted, tools):
        assert os.environ["PATH"].split(os.pathsep) == [str(unwanted), "/mnt/data/bin", str(tools)]
        assert not unwanted.exists()
        assert shutil.which("uvx") == str(tools / "uvx")
        assert Path.home() == tools.parent / "home"
        assert dependency_environment.SYSTEM_FOLDERS == (str(tools.parent / "system"),)
    assert (os.environ["PATH"], Path.home(), dependency_environment.SYSTEM_FOLDERS) == before
    assert not tools.exists()


def test_a_planted_program_is_found_before_the_tool_of_the_session() -> None:
    with stand_in_path.session("ended/guard", "herdr") as (unwanted, _):
        stand_in_path.plant(unwanted, "herdr")
        assert shutil.which("herdr") == str(unwanted / "herdr")
