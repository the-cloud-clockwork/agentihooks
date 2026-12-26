import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.context import profile_chain
from scripts import install, updater


@pytest.fixture
def wheel_install(tmp_path, monkeypatch):
    scripts = tmp_path / "env" / "bin"
    scripts.mkdir(parents=True)
    (scripts / "agentihooks").write_text("#!/bin/sh\n")
    printed = []
    monkeypatch.setattr(install, "_cprint", printed.append)
    monkeypatch.setattr(install, "_is_source_checkout", lambda: False)
    monkeypatch.setattr(install.sysconfig, "get_path", lambda name: str(scripts) if name == "scripts" else None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"unexpected subprocess {a}"))
    return scripts / "agentihooks", Path.home() / ".local" / "bin" / "agentihooks", printed


def test_wheel_install_links_its_own_cli_without_the_package_index(wheel_install):
    target, link, printed = wheel_install

    install._install_cli_tool()

    assert link.is_symlink()
    assert link.readlink() == target
    assert printed == [f"  [OK] CLI linked: {link} -> {target}"]


@pytest.mark.feature("hive-worker-runs-its-image-release")
def test_a_stale_cli_link_is_replaced(wheel_install, tmp_path):
    target, link, printed = wheel_install
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "old" / "agentihooks")

    install._install_cli_tool()

    assert link.readlink() == target


def test_a_cli_link_already_on_this_environment_is_kept(wheel_install):
    target, link, printed = wheel_install
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    before = link.lstat().st_ino

    install._install_cli_tool()

    assert link.lstat().st_ino == before
    assert printed == [f"  [OK] CLI on PATH: {link} is {target}"]


def test_a_missing_console_script_leaves_no_link(wheel_install):
    target, link, printed = wheel_install
    target.unlink()

    install._install_cli_tool()

    assert not link.is_symlink()
    assert printed == [f"  [!!] {target} not found — the agentihooks CLI was not linked"]


def test_uninstall_removes_the_cli_link(wheel_install, monkeypatch):
    target, link, printed = wheel_install
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    monkeypatch.setattr(install.shutil, "which", lambda name: None)

    assert install._cli_tool_is_installed() is True
    install._uninstall_cli_tool()

    assert not link.is_symlink()
    assert target.exists()
    assert printed == [f"  [OK] Removed CLI link: {link}"]


def _uv_run(calls, returncode=0, stderr=""):
    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, returncode, "", stderr)

    return run


@pytest.mark.feature("uv-tool-install-nats-extra")
def test_a_source_checkout_installs_the_editable_tree_with_the_nats_extra(
    wheel_install: tuple[Path, Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    printed = wheel_install[2]
    calls = []
    monkeypatch.setattr(install, "_is_source_checkout", lambda: True)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/bin/uv")
    monkeypatch.setattr(subprocess, "run", _uv_run(calls))

    install._install_cli_tool()

    assert calls == [
        (
            ["/bin/uv", "tool", "install", "--editable", "--force", ".[nats]"],
            {"cwd": str(install.AGENTIHOOKS_ROOT), "capture_output": True, "text": True},
        )
    ]
    assert printed == ["  [OK] CLI installed via: uv tool install --editable .[nats]"]


def test_a_failed_editable_install_reports_uv(wheel_install, monkeypatch):
    printed = wheel_install[2]
    monkeypatch.setattr(install, "_is_source_checkout", lambda: True)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/bin/uv")
    monkeypatch.setattr(subprocess, "run", _uv_run([], 1, " boom \n"))

    install._install_cli_tool()

    assert printed == ["  [!!] uv tool install failed: boom"]


BRAIN = (
    '[project]\nname = "agentibrain"\n[project.entry-points."agentihooks.connectors"]\nbrain = "agentibrain:brain"\n'
)
PLAIN = '[project]\nname = "plain"\n[project.scripts]\nplain = "plain:main"\n'


@pytest.fixture
def linked(tmp_path: Path) -> Callable[..., list[Path]]:
    """Link one profile for each project file, in a checkout of its own; None leaves the checkout without one."""

    def link(*projects: str | None) -> list[Path]:
        checkouts = [tmp_path / f"kernel-{number}" for number in range(len(projects))]
        rows: list[dict[str, str]] = []
        for checkout, project in zip(checkouts, projects, strict=True):
            profile = checkout / "package" / "profiles" / checkout.name
            profile.mkdir(parents=True)
            if project is not None:
                (checkout / "pyproject.toml").write_text(project)
            rows.append({"name": checkout.name, "path": str(profile)})
        profile_chain.state_path().parent.mkdir(parents=True, exist_ok=True)
        profile_chain.state_path().write_text(json.dumps({"linked_profiles": rows}))
        return checkouts

    return link


@pytest.fixture
def reinstall(wheel_install: tuple[Path, Path, list[str]], monkeypatch: pytest.MonkeyPatch) -> Callable[[], list[str]]:
    """The uv command one reinstall from a source checkout runs."""

    def run() -> list[str]:
        calls: list[tuple[list[str], dict[str, object]]] = []
        monkeypatch.setattr(install, "_is_source_checkout", lambda: True)
        monkeypatch.setattr(install.shutil, "which", lambda name: "/bin/uv")
        monkeypatch.setattr(subprocess, "run", _uv_run(calls))
        install._install_cli_tool()  # pyright: ignore[reportPrivateUsage]
        return calls[0][0]

    return run


@pytest.mark.feature("brain-package-kept-in-server-python")
def test_every_reinstall_names_the_checkout_of_a_linked_brain(
    linked: Callable[..., list[Path]], reinstall: Callable[[], list[str]], wheel_install: tuple[Path, Path, list[str]]
) -> None:
    brain, _plain = linked(BRAIN, PLAIN)
    command = ["/bin/uv", "tool", "install", "--editable", "--force", ".[nats]", "--with-editable", str(brain)]

    assert [reinstall(), reinstall()] == [command, command]
    assert wheel_install[2][0] == (
        f"  [OK] CLI installed via: uv tool install --editable .[nats] --with-editable {brain}"
    )


@pytest.mark.feature("brain-package-kept-in-server-python")
def test_an_upgrade_of_the_tool_names_the_checkout_of_a_linked_brain(linked: Callable[..., list[Path]]) -> None:
    (brain,) = linked(BRAIN)
    command = ["uv", "tool", "install", "--force", "agentihooks[nats]", "--with-editable", str(brain)]

    assert updater.upgrade_command("uv-tool") == command


@pytest.mark.feature("brain-package-kept-in-server-python")
@pytest.mark.parametrize(
    "project",
    [PLAIN, None, "not = [toml", "project = 1", "[project]\nentry-points = 1"],
    ids=["no connector", "no project file", "broken", "project is no table", "entry points are no table"],
)
def test_a_linked_profile_that_offers_no_connector_leaves_the_install_as_it_is(
    project: str | None, linked: Callable[..., list[Path]], reinstall: Callable[[], list[str]]
) -> None:
    linked(project)

    assert reinstall() == ["/bin/uv", "tool", "install", "--editable", "--force", ".[nats]"]
    assert updater.upgrade_command("uv-tool") == ["uv", "tool", "install", "--force", "agentihooks[nats]"]


@pytest.mark.feature("brain-package-kept-in-server-python")
def test_a_linked_brain_whose_checkout_is_gone_leaves_the_install_as_it_is(
    linked: Callable[..., list[Path]], reinstall: Callable[[], list[str]]
) -> None:
    (brain,) = linked(BRAIN)
    brain.rename(brain.with_name("moved"))

    assert reinstall() == ["/bin/uv", "tool", "install", "--editable", "--force", ".[nats]"]


@pytest.mark.parametrize(
    ("returncode", "stderr", "message"),
    [
        (0, "", "  [OK] Uninstalled CLI via: uv tool uninstall agentihooks"),
        (2, "error: `agentihooks` is Not Installed", "  [--] agentihooks was not installed via uv tool (skipping)"),
        (2, " disk gone \n", "  [!!] uv tool uninstall failed: disk gone"),
    ],
)
def test_uninstall_runs_uv_then_removes_the_link(wheel_install, monkeypatch, returncode, stderr, message):
    target, link, printed = wheel_install
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    calls = []
    monkeypatch.setattr(install.shutil, "which", lambda name: "/bin/uv")
    monkeypatch.setattr(subprocess, "run", _uv_run(calls, returncode, stderr))

    install._uninstall_cli_tool()

    assert calls == [(["/bin/uv", "tool", "uninstall", "agentihooks"], {"capture_output": True, "text": True})]
    assert not link.is_symlink()
    assert printed == [message, f"  [OK] Removed CLI link: {link}"]


def test_uninstall_without_uv_or_link_says_how_to_remove_it(wheel_install, monkeypatch, capsys):
    printed = wheel_install[2]
    monkeypatch.setattr(install.shutil, "which", lambda name: None)

    install._uninstall_cli_tool()

    assert printed == ["  [!!] uv not found — cannot uninstall CLI automatically."]
    assert capsys.readouterr().out == "       Remove manually: uv tool uninstall agentihooks\n"


def test_no_link_and_no_uv_means_no_cli(wheel_install, monkeypatch):
    monkeypatch.setattr(install.shutil, "which", lambda name: None)

    assert install._cli_tool_is_installed() is False
