import json
from pathlib import Path

import pytest

from scripts.feature_checks import pane_watch_finds_user_probe
from scripts.scheduler.pane_hosts import Hosts

LOGIN = """#!/bin/sh
for last do :; done
exec env -i HOME="$HOME" PATH="$REMOTE_PATH" /bin/sh -c "$last"
"""
HELPER = """#!/bin/sh
printf '%s\\n' "{place}" "$@" > "$HOME/called"
cat > "$HOME/incoming"
echo '[]'
"""


def machine(root: Path, places: dict[str, Path], remote_path: str) -> Hosts:
    pane_watch_finds_user_probe.executable(root / "bin" / "ssh", LOGIN)
    for place, folder in places.items():
        pane_watch_finds_user_probe.executable(folder / "agentihooks-pane-probe", HELPER.replace("{place}", place))
    backend = Hosts(
        {"HOME": str(root / "user home"), "PATH": f"{root / 'bin'}:/usr/bin:/bin", "REMOTE_PATH": remote_path}
    )
    backend.catalog = {"machine": {"target": "ssh://worker@automation:2222", "session": "named 'session' $HOME"}}
    return backend


@pytest.mark.feature("pane-watch-finds-user-probe")
def test_probe_in_the_users_folder_is_found_with_arguments_and_input_whole(tmp_path: Path) -> None:
    home = tmp_path / "user home"
    backend = machine(tmp_path, {"user": home / ".local" / "bin"}, "/usr/bin:/bin")
    assert backend.observe("machine") == []
    row = {"pane": "w1:p1", "last_lines": "it's \"one\"\n$HOME"}
    backend.act("machine", row, "reopen")
    called = (home / "called").read_text().splitlines()
    assert called == ["user", "reopen", "--session", "named 'session' $HOME"]
    assert json.loads((home / "incoming").read_text()) == row


@pytest.mark.feature("pane-watch-finds-user-probe")
def test_probe_on_the_system_path_wins_over_a_copy_in_the_users_folder(tmp_path: Path) -> None:
    home = tmp_path / "user home"
    system = tmp_path / "system"
    backend = machine(tmp_path, {"user": home / ".local" / "bin", "system": system}, f"{system}:/usr/bin:/bin")
    assert backend.observe("machine") == []
    assert (home / "called").read_text().splitlines()[0] == "system"


@pytest.mark.feature("pane-watch-finds-user-probe")
def test_registered_check_sees_the_probe_in_the_users_folder() -> None:
    assert pane_watch_finds_user_probe.holds() is True
