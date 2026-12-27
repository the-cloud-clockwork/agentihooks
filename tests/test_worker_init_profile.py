import argparse
import contextlib
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import init_profiles, install

START = Path(__file__).resolve().parents[1] / "deploy/worker/start.sh"


@pytest.fixture
def installed_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = install.STATE_JSON
    state.parent.mkdir(parents=True, exist_ok=True)
    profiles = tmp_path / "profiles"
    for name in ("old", "requested", "brain"):
        (profiles / name).mkdir(parents=True)
    linked = {"name": "brain", "path": str(profiles / "brain")}
    state.write_text(
        json.dumps(
            {
                "targets": {
                    "global": {
                        target: {"path": str(tmp_path / target), "profile": "old,brain"}
                        for target in ("claude", "codex")
                    }
                },
                "linked_profiles": [linked],
            }
        )
    )
    monkeypatch.setattr(install, "PROFILES_DIR", profiles)
    monkeypatch.setattr(install, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(install, "_get_user_bundle_path", lambda: None)
    monkeypatch.setattr(install, "_get_shared_bundle_path", lambda: None)
    monkeypatch.setattr(install, "_rerender_profile_homes", Mock())
    monkeypatch.setattr(install, "_update_bashrc_block", Mock())
    monkeypatch.setattr("scripts.deps_preflight.ensure", Mock())
    monkeypatch.setattr("scripts.herdr_setup.init_step", Mock())
    monkeypatch.setattr("scripts.swarm_ledger.ledger_ca.install", Mock(return_value=""))

    def persist_selection(args: argparse.Namespace) -> None:
        install._register_target_global(args.profile, args.settings_profile, args.install_target)

    monkeypatch.setattr(install, "install_global", persist_selection)
    for key in ("AGENTIHOOKS_PROFILE", "AGENTIHOOKS_SETTINGS_PROFILE", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_SWARM"):
        monkeypatch.setenv(key, "")
    return state


def run_init(monkeypatch: pytest.MonkeyPatch, arguments: list[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["agentihooks", "init", *arguments])
    install.main()


def worker_check(monkeypatch: pytest.MonkeyPatch, expected: str) -> None:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        install.query_active_profile()
    query = subprocess.CompletedProcess(["agentihooks", "--query"], 0, output.getvalue(), "")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=query))
    monkeypatch.setenv("WORKER_INSTALL_PROFILE", expected)
    script = START.read_text().split('WORKER_INSTALL_PROFILE="$worker_profile"', 1)[1]
    verifier = script.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    exec(compile(verifier, str(START), "exec"), {})


@pytest.mark.feature("hive-worker-exact-profile")
@pytest.mark.parametrize("route", ["bundle", "package"])
@pytest.mark.parametrize("requested", ["requested", "requested,brain", "brain,requested"])
def test_worker_init_changes_profile_then_passes_start_check(
    installed_home: Path, monkeypatch: pytest.MonkeyPatch, route: str, requested: str
) -> None:
    commands = re.findall(r'"\$\{install_env\[@\]\}" agentihooks init ([^\n]+)', START.read_text())
    command = next(line for line in commands if ('"${bundle[@]}"' in line) == (route == "bundle"))
    flags = ["--exact-profile"] if re.search(r"(?<!\S)--exact-profile(?=\s|;|$)", command) else []
    run_init(monkeypatch, ["--profile", requested, *flags])
    worker_check(monkeypatch, requested)
    state = json.loads(installed_home.read_text())
    assert {record["profile"] for record in state["targets"]["global"].values()} == {requested}
    assert state["linked_profiles"][0]["name"] == "brain"


@pytest.mark.feature("hive-worker-exact-profile")
@pytest.mark.parametrize("force", [False, True])
def test_exact_profile_keeps_sources_and_replaces_only_the_selected_target(
    installed_home: Path, monkeypatch: pytest.MonkeyPatch, force: bool
) -> None:
    run_init(
        monkeypatch,
        ["--profile", "requested", "--exact-profile", "--target", "codex", *(["--force"] if force else [])],
    )
    state = json.loads(installed_home.read_text())
    assert state["targets"]["global"]["codex"]["profile"] == "requested"
    if not force:
        assert state["targets"]["global"]["claude"]["profile"] == "old,brain"
    assert state["linked_profiles"][0]["name"] == "brain"


@pytest.mark.feature("hive-worker-exact-profile")
def test_exact_profile_requires_an_explicit_profile_before_changing_state(
    installed_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    previous = installed_home.read_bytes()
    with pytest.raises(SystemExit) as failure:
        run_init(monkeypatch, ["--exact-profile", "--force"])
    assert failure.value.code != 0
    assert installed_home.read_bytes() == previous


@pytest.mark.feature("hive-worker-exact-profile")
def test_exact_profile_rejects_a_recalled_profile() -> None:
    args = argparse.Namespace(exact_profile=True, init_profile=None, profile="old,brain")
    with pytest.raises(SystemExit, match="--exact-profile requires --profile"):
        init_profiles.validate(args)


@pytest.mark.feature("hive-worker-exact-profile")
@pytest.mark.parametrize("arguments, expected", [([], "old,brain"), (["--profile", "requested"], "requested,brain")])
def test_ordinary_init_still_recalls_linked_profiles(
    installed_home: Path, monkeypatch: pytest.MonkeyPatch, arguments: list[str], expected: str
) -> None:
    run_init(monkeypatch, arguments)
    state = json.loads(installed_home.read_text())
    assert {record["profile"] for record in state["targets"]["global"].values()} == {expected}


@pytest.mark.feature("hive-worker-exact-profile")
@pytest.mark.parametrize("linked_name", [None, "brain", "XXXX"])
def test_available_link_without_a_previous_chain_is_not_installed(
    installed_home: Path, monkeypatch: pytest.MonkeyPatch, linked_name: str | None
) -> None:
    state = json.loads(installed_home.read_text())
    state.pop("targets")
    if linked_name is None:
        state.pop("linked_profiles")
    else:
        state["linked_profiles"][0]["name"] = linked_name
    installed_home.write_text(json.dumps(state))
    run_init(monkeypatch, ["--profile", "requested"])
    state = json.loads(installed_home.read_text())
    assert {record["profile"] for record in state["targets"]["global"].values()} == {"requested"}


@pytest.mark.feature("hive-worker-exact-profile")
def test_legacy_init_call_keeps_linked_profiles(installed_home: Path) -> None:
    install.cmd_init_unified(argparse.Namespace(profile="requested", bundle=None, install_target="claude"))
    state = json.loads(installed_home.read_text())
    assert state["targets"]["global"]["claude"]["profile"] == "requested,brain"
