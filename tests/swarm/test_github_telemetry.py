from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from concurrent.futures import CancelledError
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import github_reads

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Path:
    assert sys.platform == "linux" and platform.machine() == "x86_64"
    home = tmp_path_factory.mktemp("github-client")
    pin = re.search(
        r"ADD --checksum=sha256:([a-f0-9]+) (https://[^\s]+/gh_[^\s]+\.tar\.gz)", (ROOT / "Dockerfile").read_text()
    )
    assert pin is not None
    version = pin[2].split("/download/v")[1].split("/")[0]
    installed = shutil.which("gh")
    if installed:
        observed = subprocess.run(
            [installed, "version"],
            env={"HOME": str(home), "GH_TELEMETRY": "disabled"},
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        if observed.stdout.startswith(f"gh version {version} "):
            return Path(installed)
    with urllib.request.urlopen(pin[2], timeout=30) as reply:
        archive = reply.read()
    assert hashlib.sha256(archive).hexdigest() == pin[1]
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as packed:
        member = next(entry for entry in packed.getmembers() if entry.name.endswith("/bin/gh"))
        binary = packed.extractfile(member)
        assert binary is not None
        executable = home / "gh"
        executable.write_bytes(binary.read())
        executable.chmod(0o755)
    return executable


@pytest.mark.feature("service-github-without-detached-helpers")
def test_the_real_image_client_leaves_no_ended_telemetry_helper(client: Path, tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("gh_telemetry_process.py")), str(client), str(tmp_path)],
        env={"HOME": str(tmp_path), "PYTHONPATH": str(ROOT), "PATH": os.defpath},
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    observed = json.loads(done.stdout)
    assert observed["returncode"] == 0
    assert observed["stdout"].startswith("gh version ")
    assert observed["stderr"] == ""
    assert observed["children"] == [], observed


@pytest.mark.parametrize("supplied", [False, True])
@pytest.mark.feature("service-github-without-detached-helpers")
def test_every_service_call_disables_helpers_without_changing_other_options(
    monkeypatch: pytest.MonkeyPatch, supplied: bool
) -> None:
    monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    monkeypatch.setenv("GH_TELEMETRY", "enabled")
    monkeypatch.setenv("KEPT_SETTING", "inherited")
    base = {"GH_TELEMETRY": "enabled", "KEPT_SETTING": "supplied"}
    options: dict[str, Any] = {"timeout": 1.25, "text": True, "check": True, "capture_output": True}
    if supplied:
        options["env"] = base
    observed = []

    def run(argv: list[str], **settings: Any) -> subprocess.CompletedProcess[str]:
        observed.append(settings)
        return subprocess.CompletedProcess(argv, 7, "answer", "diagnostic")

    result = github_reads.rest("probe", ["version"], run, **options)
    assert (result.returncode, result.stdout, result.stderr) == (7, "answer", "diagnostic")
    environment = observed[0].pop("env")
    assert environment["GH_TELEMETRY"] == "disabled"
    assert environment["KEPT_SETTING"] == ("supplied" if supplied else "inherited")
    assert observed == [{key: value for key, value in options.items() if key != "env"}]
    assert base == {"GH_TELEMETRY": "enabled", "KEPT_SETTING": "supplied"}
    assert os.environ["GH_TELEMETRY"] == "enabled"


@pytest.mark.feature("service-github-without-detached-helpers")
def test_a_call_inherits_the_disabled_helpers_of_its_process_and_keeps_its_options() -> None:
    observed = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        observed.append(options)
        return subprocess.CompletedProcess(argv, 0, "", "")

    github_reads.rest("probe", ["version"], run, timeout=1.25)
    assert os.environ["GH_TELEMETRY"] == "disabled"
    assert observed == [{"timeout": 1.25}]


@pytest.mark.feature("service-github-without-detached-helpers")
def test_a_call_disables_the_helpers_again_after_its_process_lost_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    monkeypatch.delenv("GH_TELEMETRY", raising=False)
    observed: list[tuple[set[str], str | None]] = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        observed.append((set(options), os.environ.get("GH_TELEMETRY")))
        return subprocess.CompletedProcess(argv, 0, "", "")

    github_reads.rest("probe", ["version"], run, timeout=1.25)
    assert observed == [({"timeout"}, "disabled")]


@pytest.mark.parametrize("failure", [subprocess.TimeoutExpired(["gh", "version"], 1.25), CancelledError()])
@pytest.mark.feature("service-github-without-detached-helpers")
def test_timeouts_and_cancelled_calls_keep_their_exception_and_time_limit(failure: Exception) -> None:
    observed = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        observed.append(options)
        raise failure

    with pytest.raises(type(failure)) as caught:
        github_reads.rest("probe", ["version"], run, env={"KEPT_SETTING": "value"}, timeout=1.25)
    assert caught.value is failure
    assert observed == [{"env": {"KEPT_SETTING": "value", "GH_TELEMETRY": "disabled"}, "timeout": 1.25}]


@pytest.mark.feature("service-github-without-detached-helpers")
def test_the_fresh_check_rejects_an_environment_that_still_allows_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.registered import github_telemetry_disabled

    assert github_telemetry_disabled.check()
    monkeypatch.setattr(github_reads, "_signed", lambda command, options: (command, options))
    assert not github_telemetry_disabled.check()
