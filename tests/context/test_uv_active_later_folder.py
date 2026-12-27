from pathlib import Path
from unittest.mock import patch

import pytest

from hooks.context import venv_guard
from scripts.feature_checks import uv_active_later_folder
from scripts.swarm import fresh_proof


@pytest.mark.feature("uv-active-later-folder")
def test_the_installed_guard_session_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["uv-active-later-folder"] is uv_active_later_folder.follows_later_folders
    assert uv_active_later_folder.follows_later_folders()


@pytest.mark.feature("uv-active-later-folder")
def test_the_session_check_rejects_a_guard_that_ignores_directory_changes() -> None:
    def unchanged(cwd: Path, folders: list[str]) -> Path:
        return cwd

    with patch.object(venv_guard, "after_cds", unchanged):
        assert not uv_active_later_folder.follows_later_folders()
