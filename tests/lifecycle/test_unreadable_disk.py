from pathlib import Path
from types import SimpleNamespace

import pytest

from hooks import hook_manager
from hooks.lifecycle import evict, guard
from scripts.feature_checks.hive_reading_survives_dead_drive import windows_reads


@pytest.mark.feature("hive-reading-survives-dead-drive")
@pytest.mark.parametrize("free", [5, 120])
def test_tool_call_and_eviction_never_access_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, free: int
) -> None:
    from hooks import common

    warnings: list[str] = []
    kicked: list[bool] = []
    probed: list[Path] = []
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(guard, "_home", lambda: tmp_path)
    monkeypatch.setattr(guard, "claim", lambda _payload: "")
    monkeypatch.setattr(guard, "kick", lambda force=False, home=None: kicked.append(force))
    monkeypatch.setattr(common, "inject_context", lambda text, **kwargs: warnings.append(text))
    monkeypatch.setenv("LIFECYCLE_GC_ENABLED", "true")
    monkeypatch.setenv("AGENTIHOOKS_DISK_WARN_GB", "100")

    def usage(path: Path) -> SimpleNamespace:
        probed.append(Path(path))
        return SimpleNamespace(free=free * 2**30)

    monkeypatch.setattr(guard.shutil, "disk_usage", usage)
    with windows_reads() as attempted:
        hook_manager.on_pre_tool_use(
            {"tool_name": "Read", "tool_input": {"file_path": str(tmp_path / "document")}, "cwd": str(tmp_path)}
        )
        assert guard.free_gb() == free
        assert evict.free_gb(tmp_path / "missing") == free
    assert attempted == []
    assert probed and set(probed) == {tmp_path}
    assert any("disk space is low" in warning for warning in warnings) == (free < 100)
    assert kicked == ([True] if free < 100 else [])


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
