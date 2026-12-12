import importlib
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest

from scripts import init_agent
from scripts.quick import launch, registry


def admission_module() -> ModuleType:
    return importlib.import_module("scripts.launch_admission")


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("cap", ["local slots", "hive max agents", "session ceiling", "eng lane", "swarm max agents"])
@pytest.mark.parametrize("replacement", [False, True])
def test_full_cap_admits_only_a_verified_replacement(cap: str, replacement: bool) -> None:
    admission = admission_module()
    limit = admission.Limit(cap, used=2, maximum=2, replacement=int(replacement))
    if replacement:
        admission.require_room((limit,))
    else:
        with pytest.raises(RuntimeError, match=cap):
            admission.require_room((limit,))


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_replacement_does_not_hide_an_already_exceeded_cap() -> None:
    admission = admission_module()
    with pytest.raises(RuntimeError, match="local slots"):
        admission.require_room((admission.Limit("local slots", 3, 2, 1),))


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_handoff_dry_run_smoke_refuses_a_full_fake_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    admission = admission_module()
    monkeypatch.setattr(admission, "check", Mock(side_effect=RuntimeError("local slots cap: 2 of 2 agents")))
    monkeypatch.setattr(init_agent, "_handoff_agent", lambda *args: "claude")
    monkeypatch.setattr(init_agent, "_handoff_exclude", lambda *args: "alpha")
    monkeypatch.setattr(init_agent, "_prepare_profile", lambda args, agent, flags, environ: flags)
    launcher = Mock()
    retired = Mock()
    monkeypatch.setattr(init_agent, "_write_launcher", launcher)
    monkeypatch.setattr(init_agent, "_mark_handoff", retired)
    code = init_agent.main(
        ["--handoff", "--dry-run", "--dir", str(tmp_path), "--prompt", "handoff"],
        {"HOME": str(tmp_path)},
    )
    assert code == 2
    assert "local slots" in capsys.readouterr().err
    launcher.assert_not_called()
    retired.assert_not_called()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_quick_relaunch_refuses_a_full_fake_host_without_starting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    admission = admission_module()
    seat = registry.Seat(2, "eng-1", "%2", "claude", "engineer", "old-session", registry.PENDING)
    swarm = registry.Swarm("quick", str(tmp_path), (seat,))
    monkeypatch.setattr(registry, "take", lambda *args: seat)
    monkeypatch.setattr(registry, "load", lambda *args: swarm)
    state = Mock()
    monkeypatch.setattr(registry, "set_state", state)
    monkeypatch.setattr(admission, "check", Mock(side_effect=RuntimeError("hive max agents cap: 2 of 2 agents")))
    start = Mock(return_value=0)
    result = launch.relaunch(tmp_path, seat.seat, {}, bare=lambda pane: True, start=start)
    assert "hive max agents" in result
    start.assert_not_called()
    state.assert_called_with(tmp_path, seat.seat, registry.PENDING)
