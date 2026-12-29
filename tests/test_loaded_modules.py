"""A check that lends stand ins to the loaded modules leaves nothing it loaded behind for the next one."""

import sys
from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import lent_class_dropped, loaded_modules
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
LAZY = """
import os


class Own:
    pass


def __getattr__(name):
    global Made
    if name == "Made":
        from lent_probe.part import Made as made

        Made = made
        return made
    raise AttributeError(name)
"""


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    folder = tmp_path / "lent_probe"
    folder.mkdir()
    (folder / "__init__.py").write_text(LAZY)
    (folder / "part.py").write_text("import os\n\nVALUE = 1\n\n\nclass Made:\n    pass\n")
    (folder / "user.py").write_text("from lent_probe import part\n")
    monkeypatch.syspath_prepend(tmp_path)
    for name in ("lent_probe", "lent_probe.part", "lent_probe.user"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import_module(folder.name)
    return folder.name


@pytest.mark.feature("fresh-checks-own-files")
@pytest.mark.parametrize("raises", [False, True])
def test_a_module_first_loaded_among_stand_ins_leaves_its_package_too(package: str, raises: bool) -> None:
    stand_in = ModuleType("lent_probe_tool")
    try:
        with loaded_modules.lent({"lent_probe_tool": stand_in}):
            assert import_module("lent_probe_tool") is stand_in
            import_module(f"{package}.part")
            if raises:
                raise ValueError("the check failed")
    except ValueError:
        pass

    assert "lent_probe_tool" not in sys.modules and f"{package}.part" not in sys.modules
    assert not hasattr(sys.modules[package], "part")
    assert import_module(f"{package}.user").part is import_module(f"{package}.part")


@pytest.mark.feature("fresh-checks-own-files")
def test_a_module_loaded_before_stays(package: str) -> None:
    part = import_module(f"{package}.part")
    with loaded_modules.lent({}):
        import_module(f"{package}.user")

    assert sys.modules[f"{package}.part"] is part is vars(sys.modules[package])["part"]


@pytest.mark.feature("fresh-checks-own-files")
def test_a_new_package_kept_after_lending_stays_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "lent_retained_probe"
    folder.mkdir()
    (folder / "__init__.py").write_text("from .part import Made\n")
    (folder / "part.py").write_text("class Made:\n    pass\n")
    monkeypatch.syspath_prepend(tmp_path)

    with loaded_modules.lent({}):
        with loaded_modules.lent({}):
            kept = import_module(folder.name)
            made = kept.Made

        assert folder.name not in sys.modules and f"{folder.name}.part" not in sys.modules
        assert kept.Made is kept.part.Made is made
        fresh = import_module(folder.name)
        assert fresh is not kept
        assert fresh.Made is fresh.part.Made is not made

    assert kept.Made is made
    assert fresh.Made is fresh.part.Made


@pytest.mark.feature("fresh-checks-own-files")
def test_a_class_a_package_kept_from_a_dropped_module_leaves_with_it(package: str) -> None:
    kept = sys.modules[package]
    with loaded_modules.lent({}):
        old = kept.Made
        assert vars(kept)["Made"] is old

    assert "Made" not in vars(kept)
    assert {"os", "Own"} <= vars(kept).keys()
    assert kept.Made is import_module(f"{package}.part").Made is not old


@pytest.mark.feature("fresh-checks-own-files")
def test_a_class_a_package_kept_from_a_module_loaded_before_stays(package: str) -> None:
    kept = sys.modules[package]
    made = kept.Made
    with loaded_modules.lent({}):
        import_module(f"{package}.user")

    assert vars(kept)["Made"] is made is import_module(f"{package}.part").Made


@pytest.mark.feature("fresh-checks-own-files")
def test_the_registered_check_fails_once_the_cleanup_leaves_a_class_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["lent-class-dropped"]
    assert check is lent_class_dropped.dropped
    assert check()

    def modules_only(stand_ins: Mapping[str, Any]) -> Any:
        return patch.dict(sys.modules, stand_ins)

    monkeypatch.setattr(loaded_modules, "lent", modules_only)
    assert not check()


@pytest.mark.feature("fresh-checks-own-files")
def test_no_check_patches_the_loaded_modules_itself() -> None:
    folder = Path(loaded_modules.__file__).parent
    patching = [
        path.name
        for path in sorted(folder.glob("*.py"))
        if any(form in path.read_text() for form in ("patch.dict(sys.modules", 'patch.dict("sys.modules'))
    ]
    assert patching == ["loaded_modules.py"]
