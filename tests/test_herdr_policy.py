import hashlib
import io
import json
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

import pytest

from scripts import herdr_policy, herdr_setup
from tests.herdr_shared import SHARED_CONFIG


@pytest.mark.feature("herdr-host-policy")
def test_a_matching_host_passes_the_read_only_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "herdr.toml"
    contents = SHARED_CONFIG
    config.write_text(contents)
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "herdr 0.9.5\n", "")

    monkeypatch.setattr(herdr_setup.subprocess, "run", run)
    assert herdr_setup.main(["check"]) == 0
    assert config.read_text() == contents


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize(
    ("contents", "version", "difference"),
    [
        (None, "herdr 0.9.5", "config=missing-or-invalid"),
        ("not toml", "herdr 0.9.5", "config=missing-or-invalid"),
        (
            SHARED_CONFIG,
            "herdr 0.9.2",
            "version=herdr 0.9.2",
        ),
        ("[ui]\ncopy_on_select = true\n", "herdr 0.9.5", "difference.ui.copy_on_select=changed"),
        (SHARED_CONFIG + "[mine]\nkept = 1\n", "herdr 0.9.5", "difference.mine.kept=additional"),
        ("[theme]\n", "herdr 0.9.5", "difference.theme=additional"),
    ],
)
def test_the_check_rejects_host_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    contents: str | None,
    version: str,
    difference: str,
) -> None:
    config = tmp_path / "herdr.toml"
    if contents is not None:
        config.write_text(contents)
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, version, "")

    monkeypatch.setattr(herdr_setup.subprocess, "run", run)
    assert herdr_setup.main(["check"]) == 1
    assert difference in capsys.readouterr().out
    assert (config.read_text() if config.exists() else None) == contents


@pytest.mark.feature("herdr-host-policy")
def test_the_check_lists_every_difference_without_printing_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text("[ui]\ncopy_on_select = true\n[mine]\nname = 'private-setting'\n")
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: None)
    assert herdr_setup.main(["check"]) == 1
    output = capsys.readouterr().out
    assert "version=missing" in output
    assert "difference.ui.copy_on_select=changed" in output
    assert "difference.mine.name=additional" in output
    assert "difference.update.version_check=missing" in output
    assert "difference.update.manifest_check=missing" in output
    assert "private-setting" not in output


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize("failure", [OSError, subprocess.TimeoutExpired])
def test_an_unavailable_version_fails_the_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: type[Exception]
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text(SHARED_CONFIG)
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if failure is OSError:
            raise OSError("unavailable")
        raise subprocess.TimeoutExpired(command, 15)

    monkeypatch.setattr(herdr_setup.subprocess, "run", run)
    assert herdr_setup.main(["check"]) == 1


@pytest.mark.feature("herdr-host-policy")
def test_native_install_rejects_an_artifact_outside_the_shared_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "herdr"
    target.write_bytes(b"previous-binary")
    monkeypatch.setattr(herdr_setup, "binary", lambda: str(target))
    downloads: list[str] = []

    def download(url: str, **kwargs: object) -> io.BytesIO:
        downloads.append(url)
        return io.BytesIO(b"wrong-download")

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "herdr 0.9.5", "")

    monkeypatch.setattr(urllib.request, "urlopen", download)
    monkeypatch.setattr(herdr_setup.subprocess, "run", run)
    assert herdr_setup.install() == 1
    assert target.read_bytes() == b"previous-binary"
    assert downloads == ["https://github.com/herdrdev/herdr/releases/download/v0.9.5/herdr-linux-x86_64"]


@pytest.mark.feature("herdr-host-policy")
def test_setup_applies_the_shared_settings_and_preserves_host_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text(
        "# mine\n[ui]\ncopy_on_select = true\nconfirm_close = true\n[ui.sound]\nenabled = true\npath = '/bell'\n"
        "[theme]\nname = 'terminal'\nlight_name = 'dawn'\n"
    )
    herdr_setup.apply_config(config)
    text = config.read_text()
    expected = tomllib.loads(SHARED_CONFIG)
    expected["ui"]["confirm_close"] = True
    expected["ui"]["sound"]["path"] = "/bell"
    expected["theme"]["light_name"] = "dawn"
    assert tomllib.loads(text) == expected
    assert text.startswith("# mine\n")


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize(
    ("line", "other", "setting"),
    [
        ("onboarding = false\n", "onboarding = true\n", "onboarding"),
        ('name = "one-dark"\n', 'name = "terminal"\n', "theme.name"),
        ("auto_switch = false\n", "auto_switch = true\n", "theme.auto_switch"),
        ('status_indicators = "symbols"\n', 'status_indicators = "dots"\n', "ui.status_indicators"),
        ("[ui.sound]\nenabled = false\n", "[ui.sound]\nenabled = true\n", "ui.sound.enabled"),
        ('goto = ["ctrl+alt+s"]\n', 'goto = ["prefix+g"]\n', "keys.goto"),
    ],
)
def test_a_host_without_a_workstation_preference_drifts_until_setup_applies_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    line: str,
    other: str,
    setting: str,
) -> None:
    config = tmp_path / "herdr.toml"
    monkeypatch.setattr(herdr_policy, "installed_version", lambda exe: "herdr 0.9.5")
    for replacement, state in (("", "missing"), (other, "changed")):
        config.write_text(SHARED_CONFIG.replace(line, replacement))
        assert herdr_policy.check("/bin/herdr", config) == 1
        assert f"difference.{setting}={state}" in capsys.readouterr().out.splitlines()
        herdr_setup.apply_config(config)
        assert herdr_policy.check("/bin/herdr", config) == 0
        assert "difference." not in capsys.readouterr().out


@pytest.mark.feature("herdr-host-policy")
def test_image_install_resolves_the_same_policy_as_native_setup(tmp_path: Path) -> None:
    from scripts.swarm_v2 import worker_image

    root = Path(__file__).resolve().parents[1]
    lock = json.loads((root / "docker/swarm-node/versions.lock").read_text())
    lock["tools"]["herdr"] = {"policy": "herdr.json"}
    path = tmp_path / "versions.lock"
    path.write_text(json.dumps(lock))
    (tmp_path / "requirements.lock").write_bytes((root / "docker/swarm-node/requirements.lock").read_bytes())
    (tmp_path / "herdr.json").write_bytes((root / "scripts/packaging/herdr.json").read_bytes())
    artifact = worker_image.load_lock(path, "amd64")["tools"]["herdr"]
    assert artifact["version"] == "0.9.5"
    assert artifact["sha256"] == "14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d"


@pytest.mark.feature("herdr-host-policy")
def test_an_installed_binary_does_not_override_a_recorded_opt_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    herdr_setup.record(False)
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")
    configured: list[bool] = []
    monkeypatch.setattr(herdr_setup, "configure", lambda: configured.append(True) or 0)
    monkeypatch.setattr(herdr_setup, "integration_status", lambda: {})
    herdr_setup.init_step("", interactive=False)
    assert configured == []
    assert herdr_setup.status() == 0
    assert "enabled=false" in capsys.readouterr().out


@pytest.mark.feature("herdr-host-policy")
def test_disable_remembers_the_choice_without_configuring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")
    assert herdr_setup.main(["disable"]) == 0
    assert herdr_setup.choice() is False


@pytest.mark.feature("herdr-host-policy")
def test_launch_respects_opt_out_and_keeps_explicit_host_selection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import herdr_host, init_agent

    (tmp_path / "state.json").write_text(json.dumps({"herdr": {"enabled": False}}))
    monkeypatch.setattr(herdr_host, "binary", lambda: "/bin/herdr")
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    assert init_agent._select_host("", environ) == ("native", False)
    assert init_agent._select_host("herdr", environ) == ("herdr", True)
    assert init_agent._select_host("", {**environ, "AGENTIHOOKS_TERMINAL_HOST": "herdr"}) == ("herdr", True)


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize("action", ["install", "configure"])
def test_policy_maintenance_preserves_a_recorded_opt_out(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    herdr_setup.record(False)
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")
    monkeypatch.setattr(herdr_setup, "install", lambda: 0)
    monkeypatch.setattr(herdr_setup, "configure", lambda: 0)
    assert herdr_setup.main([action]) == 0
    assert herdr_setup.choice() is False


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize("resume", [True, False])
def test_configure_then_check_preserves_the_native_resume_choice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], resume: bool
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text(f"[session]\nresume_agents_on_restore = {str(resume).lower()}\n")
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setenv(herdr_setup.RESUME_ENV, "on" if resume else "off")
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")
    monkeypatch.setattr(
        herdr_setup.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "herdr 0.9.5", ""),
    )
    herdr_setup.apply_config(config)
    assert tomllib.loads(config.read_text())["session"]["resume_agents_on_restore"] is resume
    assert herdr_setup.main(["check"]) == 0
    output = capsys.readouterr().out
    assert "override.session.resume_agents_on_restore=preserved" in output
    report = dict(line.split("=", 1) for line in output.splitlines())
    assert report["config"] == report["expected.config"]


@pytest.mark.feature("herdr-host-policy")
def test_enabled_initialization_replaces_an_existing_version_outside_the_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    herdr_setup.record(True)
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")
    monkeypatch.setattr(
        herdr_setup.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "herdr 0.9.0", ""),
    )
    actions: list[str] = []
    monkeypatch.setattr(herdr_setup, "install", lambda: actions.append("install") or 0)
    monkeypatch.setattr(herdr_setup, "configure", lambda: actions.append("configure") or 0)
    herdr_setup.init_step("", interactive=False)
    assert actions == ["install", "configure"]


@pytest.mark.feature("herdr-host-policy")
def test_native_install_replaces_the_writable_binary_selected_on_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm_v2 import worker_image

    target = tmp_path / "herdr"
    target.write_bytes(b"old")
    monkeypatch.setattr(herdr_setup, "binary", lambda: str(target))
    monkeypatch.setattr(worker_image, "fetch", lambda name, artifact, cache: b"pinned")
    monkeypatch.setattr(
        herdr_setup.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "herdr 0.9.5", ""),
    )
    assert herdr_setup.install() == 0
    assert target.read_bytes() == b"pinned"


@pytest.mark.feature("herdr-host-policy")
def test_native_install_can_replace_a_running_binary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.swarm_v2 import worker_image

    target = tmp_path / "herdr"
    target.write_bytes(Path("/bin/sleep").read_bytes())
    target.chmod(0o755)
    monkeypatch.setattr(herdr_setup, "binary", lambda: str(target))
    monkeypatch.setattr(worker_image, "fetch", lambda name, artifact, cache: b"pinned")
    monkeypatch.setattr(
        herdr_setup.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "herdr 0.9.5", ""),
    )
    process = subprocess.Popen([str(target), "60"])
    try:
        assert herdr_setup.install() == 0
        assert target.read_bytes() == b"pinned"
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.mark.feature("herdr-host-policy")
def test_the_check_rejects_a_non_boolean_resume_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text(SHARED_CONFIG + "[session]\nresume_agents_on_restore = 'false'\n")
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")
    monkeypatch.setattr(
        herdr_setup.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "herdr 0.9.5", ""),
    )
    assert herdr_setup.main(["check"]) == 1
    output = capsys.readouterr().out
    assert "difference.session.resume_agents_on_restore=additional" in output
    assert "override.session.resume_agents_on_restore=preserved" not in output


@pytest.mark.feature("herdr-host-policy")
def test_a_failed_version_probe_is_rejected_even_with_matching_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text(SHARED_CONFIG)
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(config))
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")
    monkeypatch.setattr(
        herdr_setup.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 1, "herdr 0.9.5", ""),
    )
    assert herdr_setup.main(["check"]) == 1


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize("rejection", ["missing-checksum", "unsupported-architecture", "mismatched-binary"])
def test_image_rejection_fixtures_mutate_the_shared_policy(tmp_path: Path, rejection: str) -> None:
    from scripts.swarm_v2 import worker_image

    root = Path(__file__).parents[1]
    path = tmp_path / "versions.lock"
    for name in ("versions.lock", "requirements.lock"):
        (tmp_path / name).write_bytes((root / "docker/swarm-node" / name).read_bytes())
    (tmp_path / "herdr.json").write_bytes((root / "scripts/packaging/herdr.json").read_bytes())
    source = (root / "docker/swarm-node/smoke.sh").read_text()
    mutation = source.split("for rejection in missing-checksum unsupported-architecture mismatched-binary; do\n", 1)[1]
    mutation = mutation.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    result = subprocess.run([sys.executable, "-c", mutation, str(path), rejection], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    if rejection == "mismatched-binary":
        assert worker_image.load_lock(path, "amd64")["tools"]["herdr"]["sha256"] == "0" * 64
    else:
        message = "invalid artifact lock: herdr" if rejection == "missing-checksum" else "unsupported architecture"
        with pytest.raises(ValueError, match=message):
            worker_image.load_lock(path, "amd64")


@pytest.mark.feature("herdr-host-policy")
def test_the_version_probe_captures_text_with_a_bounded_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert command == ["/opt/herdr", "--version"]
        assert kwargs == {"capture_output": True, "text": True, "timeout": 15}
        return subprocess.CompletedProcess(command, 0, "  herdr 0.9.5\n", "")

    monkeypatch.setattr(herdr_policy.subprocess, "run", run)
    assert herdr_policy.installed_version("/opt/herdr") == "herdr 0.9.5"


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize("resume", [True, False])
def test_the_policy_report_has_canonical_shared_and_full_fingerprints(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], resume: bool
) -> None:
    contents = (
        "onboarding = false\n"
        "[update]\nversion_check = false\nmanifest_check = false\n"
        '[keys]\ngoto = ["ctrl+alt+s"]\n'
        '[ui]\nstatus_indicators = "symbols"\ncopy_on_select = false\nsound.enabled = false\n'
        '[theme]\nname = "one-dark"\nauto_switch = false\n'
        f"[session]\nresume_agents_on_restore = {str(resume).lower()}\n"
    )
    config = tmp_path / "herdr.toml"
    config.write_text(contents)
    monkeypatch.setattr(herdr_policy, "installed_version", lambda exe: "herdr 0.9.5")
    assert herdr_policy.check("/bin/herdr", config) == 0
    report = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    full = tomllib.loads(contents)
    expected_full = hashlib.sha256(json.dumps(full, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    del full["session"]
    expected_shared = hashlib.sha256(json.dumps(full, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert report == {
        "expected.version": "herdr 0.9.5",
        "expected.config": expected_shared,
        "version": "herdr 0.9.5",
        "config.full": expected_full,
        "override.session.resume_agents_on_restore": "preserved",
        "config": expected_shared,
    }
    assert config.read_text() == contents


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize("contents", [None, "invalid toml"])
def test_the_policy_reports_an_unavailable_probe_and_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    contents: str | None,
) -> None:
    config = tmp_path / "herdr.toml"
    if contents is not None:
        config.write_text(contents)
    monkeypatch.setattr(herdr_policy, "installed_version", lambda exe: None)
    assert herdr_policy.check("/bin/herdr", config) == 1
    output = capsys.readouterr().out.splitlines()
    assert output[-2:] == ["version=unavailable", "config=missing-or-invalid"]


@pytest.mark.feature("herdr-host-policy")
def test_a_later_changed_setting_cannot_clear_an_earlier_drift(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "herdr.toml"
    config.write_text(
        SHARED_CONFIG.replace("copy_on_select = false", "copy_on_select = true").replace(
            "_check = false", "_check = true"
        )
    )
    monkeypatch.setattr(herdr_policy, "installed_version", lambda exe: "herdr 0.9.5")
    assert herdr_policy.check("/bin/herdr", config) == 1
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("difference.")] == [
        "difference.ui.copy_on_select=changed",
        "difference.update.manifest_check=changed",
        "difference.update.version_check=changed",
    ]


@pytest.mark.feature("herdr-host-policy")
def test_recorded_choices_use_the_default_home_when_no_home_override_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    home = tmp_path / ".agentihooks"
    home.mkdir()
    (home / "state.json").write_text('{"herdr":{"enabled":false}}')
    assert herdr_setup.choice({}) is False


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize(("system", "machine"), [("Darwin", "x86_64"), ("Linux", "aarch64")])
def test_native_install_reports_unsupported_platforms_without_downloading(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], system: str, machine: str
) -> None:
    import platform

    from scripts.swarm_v2 import worker_image

    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)

    def unexpected_install(lock: object, destination: Path) -> None:
        pytest.fail("unsupported platforms must not download an artifact")

    monkeypatch.setattr(worker_image, "install_tools", unexpected_install)
    assert herdr_setup.install() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "[herdr] the shared artifact requires Linux amd64\n"


@pytest.mark.feature("herdr-host-policy")
@pytest.mark.parametrize("existing", [True, False])
def test_native_install_stages_on_the_destination_filesystem_and_creates_the_fallback_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, existing: bool
) -> None:
    import platform

    from scripts.swarm_v2 import worker_image

    home = tmp_path / "new-home"
    destination = home / ".local" / "bin"
    selected = tmp_path / "readonly" / "herdr"
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "amd64")
    monkeypatch.setattr(herdr_setup, "binary", lambda: str(selected) if existing else None)
    monkeypatch.setattr(herdr_setup.os, "access", lambda path, mode: False)
    staged_paths: list[Path] = []

    def install_tools(lock: object, staged: Path) -> None:
        assert staged.parent == destination
        assert staged.name.startswith(".herdr-")
        assert staged.is_dir()
        staged_paths.append(staged)
        (staged / "herdr").write_bytes(b"verified-artifact")

    monkeypatch.setattr(worker_image, "install_tools", install_tools)
    assert herdr_setup.install() == 0
    assert (destination / "herdr").read_bytes() == b"verified-artifact"
    assert not selected.exists()
    assert len(staged_paths) == 1
    assert not staged_paths[0].exists()
    assert list(destination.iterdir()) == [destination / "herdr"]


@pytest.mark.feature("herdr-host-policy")
def test_native_install_reports_failures_on_standard_error_and_cleans_the_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_v2 import worker_image

    target = tmp_path / "herdr"
    target.write_bytes(b"old")
    monkeypatch.setattr(herdr_setup, "binary", lambda: str(target))

    def fail_install(lock: object, staged: Path) -> None:
        raise ValueError("artifact-rejected")

    monkeypatch.setattr(worker_image, "install_tools", fail_install)
    assert herdr_setup.install() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "[herdr] installation failed: artifact-rejected\n"
    assert target.read_bytes() == b"old"
    assert list(tmp_path.glob(".herdr-*")) == []


@pytest.mark.feature("herdr-host-policy")
def test_pinned_initialization_keeps_the_existing_binary_without_reinstalling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    herdr_setup.record(True)
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")

    def version(exe: str | None) -> str:
        assert exe == "/bin/herdr"
        return "herdr 0.9.5"

    monkeypatch.setattr(herdr_policy, "installed_version", version)
    actions: list[str] = []
    monkeypatch.setattr(herdr_setup, "install", lambda: actions.append("install") or 0)
    monkeypatch.setattr(herdr_setup, "configure", lambda: actions.append("configure") or 0)
    herdr_setup.init_step("", interactive=False)
    assert actions == ["configure"]


@pytest.mark.feature("herdr-host-policy")
def test_enable_persists_the_recorded_choice_and_configures_the_existing_binary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    herdr_setup.record(False)
    monkeypatch.setattr(herdr_setup, "binary", lambda: "/bin/herdr")
    actions: list[str] = []
    monkeypatch.setattr(herdr_setup, "configure", lambda: actions.append("configure") or 0)
    assert herdr_setup.main(["enable"]) == 0
    assert herdr_setup.choice() is True
    assert actions == ["configure"]


@pytest.mark.feature("herdr-host-policy")
def test_unknown_actions_are_rejected_before_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    actions: list[str] = []
    monkeypatch.setattr(herdr_setup, "configure", lambda: actions.append("configure") or 0)
    with pytest.raises(SystemExit) as stopped:
        herdr_setup.main(["unknown"])
    assert stopped.value.code == 2
    assert actions == []
