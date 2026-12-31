from pathlib import Path
from types import SimpleNamespace

import pytest

from hooks.lifecycle import evict, guard


@pytest.mark.feature("hive-reading-survives-dead-drive")
@pytest.mark.parametrize("operation", ["stat", "usage"])
def test_optional_unreadable_disk_is_skipped_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], operation: str
) -> None:
    windows = Path("/mnt/c")
    original_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(guard, "_home", lambda: tmp_path)
    monkeypatch.setattr(evict, "EXTRA_FILESYSTEMS", (str(windows),))

    def is_dir(path: Path) -> bool:
        if path in (windows, windows / "Windows"):
            if operation == "stat":
                raise OSError(5, "Input/output error", str(path))
            return True
        return original_is_dir(path)

    def usage(path: Path) -> SimpleNamespace:
        if path == windows:
            raise OSError(5, "Input/output error", str(path))
        return SimpleNamespace(free=120 * 2**30)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(guard.shutil, "disk_usage", usage)
    for _ in range(2):
        assert guard.free_gb() == 120
        assert evict.free_gb(tmp_path) == 120
    output = capsys.readouterr().err
    assert output.count("/mnt/c") == 1


@pytest.mark.feature("hive-reading-survives-dead-drive")
def test_required_disk_error_is_not_treated_as_free_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(guard, "_home", lambda: tmp_path)

    def usage(path: Path) -> SimpleNamespace:
        raise OSError(5, "Input/output error", str(path))

    monkeypatch.setattr(guard.shutil, "disk_usage", usage)
    with pytest.raises(OSError):
        guard.free_gb()
    with pytest.raises(OSError):
        evict.free_gb(tmp_path)
