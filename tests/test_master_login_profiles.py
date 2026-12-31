from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import master_login_profile_cli


def module() -> Any:
    return importlib.import_module("scripts.master_login_profiles")


def local_state(folder: Path, rows: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    cache = {directory: {"user_name": email, "name": f"Name {directory}"} for directory, email in rows.items()}
    (folder / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
    for directory in rows:
        (folder / directory).mkdir(exist_ok=True)


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    profiles = module()
    monkeypatch.setattr(profiles.sys, "platform", "linux")
    monkeypatch.setattr(profiles.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "agentihooks")
    monkeypatch.setattr(profiles.shutil, "which", lambda command, **kwargs: "/fake/google-chrome")
    environ = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config"), "PATH": "/fake"}
    local_state(tmp_path / "config" / "google-chrome", {"Default": "one@example.com", "Profile 1": "two@example.com"})
    return environ


@pytest.mark.parametrize("system", ["linux", "darwin", "wsl", "wsl_service"])
@pytest.mark.feature("login-slot-chrome-profile")
def test_discovers_signed_in_profiles_on_each_system(
    system: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = module()
    monkeypatch.setattr(profiles.sys, "platform", "darwin" if system == "darwin" else "linux")
    environ = {"HOME": str(tmp_path), "PATH": "/fake"}
    executable = tmp_path / "chrome"
    executable.touch()
    monkeypatch.setattr(profiles.shutil, "which", lambda command, **kwargs: str(executable))
    if system == "darwin":
        folder = tmp_path / "Library" / "Application Support" / "Google" / "Chrome"
        monkeypatch.setattr(profiles, "MAC_CHROME", executable)
    elif system.startswith("wsl"):
        environ["WSL_DISTRO_NAME"] = "Synthetic"
        folder = tmp_path / ".config" / "google-chrome"
    else:
        folder = tmp_path / ".config" / "google-chrome"
    local_state(
        folder, {"Default": "one@example.com", "Profile 1": "two@example.com", "Profile 6": "three@example.com"}
    )
    found = profiles.discover(environ)
    assert [(row.directory, row.email) for row in found] == [
        ("Default", "one@example.com"),
        ("Profile 1", "two@example.com"),
        ("Profile 6", "three@example.com"),
    ]
    assert all(row.user_data == folder for row in found)


@pytest.mark.feature("login-machine-chosen")
@pytest.mark.parametrize("system", ["linux", "darwin"])
@pytest.mark.parametrize("named", ["{home}/own-chrome", "{home}/own-chrome/", "~/own-chrome"])
def test_the_folder_a_machine_names_is_the_only_one_read(
    system: str, named: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = module()
    monkeypatch.setattr(profiles.sys, "platform", system)
    executable = tmp_path / "chrome"
    executable.touch()
    monkeypatch.setattr(profiles.shutil, "which", lambda command, **kwargs: str(executable))
    monkeypatch.setattr(profiles, "MAC_CHROME", executable)
    local_state(tmp_path / ".config" / "google-chrome", {"Default": "other@example.com"})
    local_state(tmp_path / "own-chrome", {"Default": "one@example.com"})
    environ = {
        "HOME": str(tmp_path),
        "PATH": "/fake",
        "AGENTIHOOKS_LOGIN_CHROME_FOLDER": named.format(home=tmp_path),
    }
    assert [(row.email, row.user_data) for row in profiles.discover(environ)] == [
        ("one@example.com", tmp_path / "own-chrome")
    ]


@pytest.mark.feature("login-machine-chosen")
@pytest.mark.parametrize("named", ["", "  "])
def test_an_empty_folder_name_keeps_the_folder_of_the_system(machine: dict[str, str], named: str) -> None:
    profiles = module()
    folder = Path(machine["XDG_CONFIG_HOME"]) / "google-chrome"
    assert profiles._locations({**machine, "AGENTIHOOKS_LOGIN_CHROME_FOLDER": named}) == [
        (folder, "/fake/google-chrome")
    ]


@pytest.mark.feature("login-machine-chosen")
def test_a_named_folder_on_a_windows_drive_is_never_read_on_linux(machine: dict[str, str]) -> None:
    profiles = module()
    drive = str(Path("/mnt") / "c" / "chrome")
    assert profiles._locations({**machine, "AGENTIHOOKS_LOGIN_CHROME_FOLDER": drive}) == []


@pytest.mark.feature("login-slot-chrome-profile")
def test_saved_slot_opens_only_its_exact_chrome_profile(
    machine: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = module()
    chosen = profiles.select(2, "twoatexample_com", machine, "Profile 1")
    profiles.completed(2, chosen, "two@example.com", machine)
    run = Mock()
    monkeypatch.setattr(profiles.subprocess, "Popen", run)
    profiles.open_url(profiles.bound(2, "twoatexample_com", machine), "https://example.com/", machine)
    argv = run.call_args.args[0]
    assert run.call_args.kwargs["start_new_session"] is True
    assert argv == [
        "/fake/google-chrome",
        f"--user-data-dir={chosen.user_data}",
        "--profile-directory=Profile 1",
        "https://example.com/",
    ]
    assert "wslview" not in str(argv)
    assert "BROWSER" not in json.dumps(profiles.rows())


@pytest.mark.feature("login-slot-chrome-profile")
def test_linux_chrome_receives_its_local_path_and_exact_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    profiles = module()
    run = Mock()
    monkeypatch.setattr(profiles.subprocess, "Popen", run)
    selected = profiles.Profile(
        "invented@example.test",
        "Profile 6",
        "Six",
        Path("/home/synthetic/.config/google-chrome"),
        "/usr/bin/google-chrome",
    )
    profiles.open_url(selected, "https://example.com/", {})
    assert run.call_args.args[0] == [
        "/usr/bin/google-chrome",
        "--user-data-dir=/home/synthetic/.config/google-chrome",
        "--profile-directory=Profile 6",
        "https://example.com/",
    ]


@pytest.mark.feature("login-slot-chrome-profile")
def test_two_profiles_of_one_account_keep_the_explicit_choice(machine: dict[str, str]) -> None:
    profiles = module()
    folder = Path(machine["XDG_CONFIG_HOME"]) / "google-chrome"
    local_state(folder, {"Default": "one@example.com", "Profile 2": "one@example.com"})
    chosen = profiles.select(1, "oneatexample_com", machine, "Profile 2")
    profiles.completed(1, chosen, "one@example.com", machine)
    assert profiles.bound(1, "oneatexample_com", machine).directory == "Profile 2"
    with pytest.raises(profiles.ProfileRefused, match="--chrome-profile"):
        profiles.select(3, "oneatexample_com", machine)


@pytest.mark.feature("login-slot-chrome-profile")
def test_missing_or_changed_profile_is_refused_before_any_open(machine: dict[str, str]) -> None:
    profiles = module()
    chosen = profiles.select(1, "oneatexample_com", machine, "Default")
    profiles.completed(1, chosen, "one@example.com", machine)
    local_state(chosen.user_data, {"Default": "other@example.com"})
    with pytest.raises(profiles.ProfileRefused, match="one@example.com.*--chrome-profile"):
        profiles.bound(1, "oneatexample_com", machine)
    with pytest.raises(profiles.ProfileRefused, match="missingatexample_com.*Chrome"):
        profiles.select(3, "missingatexample_com", machine, "Profile 1")


@pytest.mark.feature("login-slot-chrome-profile")
@pytest.mark.parametrize(
    ("expected", "received"), [("one@example.com", "other@example.com"), ("one+tag@example.com", "one-tag@example.com")]
)
def test_wrong_returned_account_never_writes_a_map(machine: dict[str, str], expected: str, received: str) -> None:
    profiles = module()
    local_state(Path(machine["XDG_CONFIG_HOME"]) / "google-chrome", {"Default": expected})
    chosen = profiles.select(1, expected, machine, "Default")
    with pytest.raises(profiles.ProfileRefused, match="account"):
        profiles.completed(1, chosen, received, machine)
    assert profiles.rows() == {}


@pytest.mark.feature("login-slot-chrome-profile")
def test_machine_without_chrome_keeps_manual_link_and_has_no_row(
    machine: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = module()
    monkeypatch.setattr(profiles.shutil, "which", lambda *args, **kwargs: None)
    assert profiles.discover(machine) == ()
    assert profiles.select(1, "oneatexample_com", machine) is None
    profiles.completed(1, None, "one@example.com", machine)
    assert profiles.rows() == {}
    with pytest.raises(profiles.ProfileRefused, match="Chrome"):
        profiles.bound(1, "oneatexample_com", machine)


@pytest.mark.feature("login-slot-chrome-profile")
def test_installed_chrome_without_a_signed_in_profile_is_refused(machine: dict[str, str]) -> None:
    profiles = module()
    local_state(Path(machine["XDG_CONFIG_HOME"]) / "google-chrome", {"Default": ""})
    with pytest.raises(profiles.ProfileRefused, match="oneatexample_com.*Chrome"):
        profiles.select(1, "oneatexample_com", machine)


@pytest.mark.feature("login-slot-chrome-profile")
def test_callback_without_selected_profile_only_binds_an_unambiguous_account(machine: dict[str, str]) -> None:
    profiles = module()
    profiles.completed(1, None, "one@example.com", machine)
    assert profiles.bound(1, "oneatexample_com", machine).directory == "Default"
    local_state(
        Path(machine["XDG_CONFIG_HOME"]) / "google-chrome",
        {"Profile 3": "two@example.com", "Profile 4": "two@example.com"},
    )
    profiles.completed(2, None, "two@example.com", machine)
    assert "2" not in profiles.rows()


@pytest.mark.feature("login-slot-chrome-profile")
def test_updating_one_binding_preserves_other_slots_and_only_metadata(machine: dict[str, str]) -> None:
    profiles = module()
    for number, account, directory in ((1, "one@example.com", "Default"), (2, "two@example.com", "Profile 1")):
        selected = profiles.select(number, account, machine, directory)
        profiles.completed(number, selected, account, machine)
    assert set(profiles.rows()) == {"1", "2"}
    assert profiles.rows()["2"]["directory"] == "Profile 1"
    assert profiles.rows()["1"]["email"] == "one@example.com"
    assert not {"grant", "accessToken", "refreshToken", "password"}.intersection(profiles.rows()["1"])


@pytest.mark.feature("login-slot-chrome-profile")
def test_automatic_resolution_requires_a_valid_mapping(machine: dict[str, str]) -> None:
    profiles = module()
    assert profiles.for_account("oneatexample_com", machine) is None
    selected = profiles.select(1, "oneatexample_com", machine, "Default")
    profiles.completed(1, selected, "one@example.com", machine)
    assert profiles.for_account("oneatexample_com", machine)[0] == 1
    local_state(selected.user_data, {"Default": "other@example.com"})
    assert profiles.for_account("oneatexample_com", machine) is None


@pytest.mark.feature("login-slot-chrome-profile")
def test_automatic_sign_in_without_a_map_starts_no_native_login(
    machine: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import master_login_renewal as renewal

    started = Mock(side_effect=AssertionError("must refuse before native login"))
    monkeypatch.setattr(renewal.native, "start", started)
    reason = renewal.by_browser(machine, tmp_path / "claude", "oneatexample_com")
    assert "oneatexample_com" in reason and "Chrome" in reason and "--set-browser" in reason
    started.assert_not_called()


@pytest.mark.feature("login-slot-chrome-profile")
def test_profile_directory_cannot_escape_the_chrome_home(machine: dict[str, str]) -> None:
    profiles = module()
    folder = Path(machine["XDG_CONFIG_HOME"]) / "google-chrome"
    cache = {"../outside": {"user_name": "escape@example.com", "name": "Escaped"}}
    (folder / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
    assert profiles.discover(machine) == ()


@pytest.mark.feature("login-slot-chrome-profile")
def test_mapping_flags_show_and_change_without_a_login(
    machine: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import claude_login
    from scripts import master_claude_login as login

    profiles = module()
    saved = login.home(1)
    saved.mkdir(parents=True)
    (saved / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "one@example.com"}}))
    monkeypatch.setattr(claude_login, "master", Mock(side_effect=AssertionError("must not sign in")))
    assert (
        claude_login.main(["--master", "--slot", "1", "--set-browser", "--chrome-profile", "Default"], environ=machine)
        == 0
    )
    assert claude_login.main(["--master", "--browser-map"], environ=machine) == 0
    shown = capsys.readouterr().out
    assert "Default" in shown and "one@example.com" in shown
    assert profiles.rows()["1"]["directory"] == "Default"
    assert master_login_profile_cli.label(1) == "Chrome Name Default (Default)"


@pytest.mark.feature("login-slot-chrome-profile")
@pytest.mark.parametrize(
    ("expected", "received"), [("one@example.com", "other@example.com"), ("one+tag@example.com", "one-tag@example.com")]
)
def test_wrong_account_manual_callback_changes_no_slot_or_map(
    machine: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expected: str, received: str
) -> None:
    from types import SimpleNamespace

    from scripts import claude_login
    from scripts import master_claude_login as login
    from scripts.openbao_step import Console

    local_state(Path(machine["XDG_CONFIG_HOME"]) / "google-chrome", {"Default": expected})
    rendered = tmp_path / "rendered"
    rendered.mkdir()
    (rendered / login.CONFIG).write_text("{}")
    saved = login.home(1)
    saved.mkdir(parents=True)
    before = json.dumps({login.ACCOUNT: {"emailAddress": expected}})
    grant = json.dumps({login.GRANT: {"accessToken": "old"}})
    (saved / login.CONFIG).write_text(before)
    (saved / login.CREDENTIALS).write_text(grant)
    store = Mock(side_effect=AssertionError("store must not be touched"))
    monkeypatch.setattr(claude_login.openbao_step, "target", store)

    def run(argv: list[str], env: dict[str, str]) -> SimpleNamespace:
        Path(env["CLAUDE_CONFIG_DIR"], login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": received}}))
        Path(env["CLAUDE_CONFIG_DIR"], login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"accessToken": "new"}}))
        return SimpleNamespace(returncode=0)

    deps = claude_login.Deps(console=Console(tty=lambda: False), run=run, render=lambda _: rendered)
    assert claude_login.master(True, machine, deps, 1, "Default") == 1
    assert (saved / login.CONFIG).read_text() == before
    assert (saved / login.CREDENTIALS).read_text() == grant
    assert module().rows() == {}
    store.assert_not_called()
