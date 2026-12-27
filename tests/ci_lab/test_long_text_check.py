import errno
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.ci_lab import run_tests
from scripts.feature_checks import lab_long_text
from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-long-recorded-text")
def test_the_registered_long_text_check_keeps_real_files() -> None:
    assert fresh_proof.CHECKS["lab-long-text-kept"]()


@pytest.mark.feature("lab-long-recorded-text")
def test_the_long_text_check_exposes_the_original_file_name_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_tests, "_is_file", Path.is_file)

    with pytest.raises(OSError) as caught:
        lab_long_text.kept()

    assert caught.value.errno == errno.ENAMETOOLONG


@pytest.mark.feature("lab-long-recorded-text")
def test_the_long_text_check_rejects_lost_real_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_tests, "outside", Mock(return_value=()))

    assert not lab_long_text.kept()
