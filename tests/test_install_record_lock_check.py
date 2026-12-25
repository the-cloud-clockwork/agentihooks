"""The fresh session check of the installer answers no once the uninstall lock or the byte exact rewrite is taken out."""

from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import install_record_lock
from scripts.swarm import fresh_proof
from scripts.targets import _common, codex_target, copilot_target

pytestmark = pytest.mark.unit


@pytest.mark.feature("install-record-lock")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["install-record-lock"] is install_record_lock.held
    assert install_record_lock.held() is True


@pytest.mark.feature("install-record-lock")
def test_the_check_passes_in_this_process_too() -> None:
    assert install_record_lock.played(Path.home()) is True


@pytest.mark.feature("install-record-lock")
def test_the_check_fails_once_an_uninstall_takes_no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    install: Any = _common._install_module()
    monkeypatch.setattr(install, "uninstall_global", install.uninstall_global.__wrapped__)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-persona-same-bytes")
@pytest.mark.parametrize("target", [codex_target, copilot_target])
def test_the_check_fails_once_a_repeated_install_adds_a_blank_line(
    target: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = _common.write_persona

    def without_the_fix(dst: Path, text: str, header: str, footer: str) -> str:
        if dst.exists():
            dst.write_text(dst.read_text().replace(footer, f"{footer}\n", 1))
        return write(dst, text, header, footer)

    monkeypatch.setattr(target, "write_persona", without_the_fix)
    assert install_record_lock.played(Path.home()) is False


@pytest.mark.feature("install-record-lock")
def test_the_check_refuses_a_home_that_is_not_the_one_of_its_process(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="given home"):
        install_record_lock.played(tmp_path)
