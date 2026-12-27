"""A check that lends stand ins to the loaded modules leaves nothing it loaded behind for the next one."""

import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from scripts.feature_checks import loaded_modules

pytestmark = pytest.mark.unit


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    folder = tmp_path / "lent_probe"
    folder.mkdir()
    (folder / "__init__.py").write_text("")
    (folder / "part.py").write_text("VALUE = 1\n")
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
def test_no_check_patches_the_loaded_modules_itself() -> None:
    folder = Path(loaded_modules.__file__).parent
    patching = [
        path.name
        for path in sorted(folder.glob("*.py"))
        if any(form in path.read_text() for form in ("patch.dict(sys.modules", 'patch.dict("sys.modules'))
    ]
    assert patching == ["loaded_modules.py"]
