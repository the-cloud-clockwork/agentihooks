from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts import ci_record_download


@pytest.mark.feature("test-record-client-timing")
def test_download_reports_admission_and_byte_times_without_changing_bytes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the diagnostic must not write a file")

    monkeypatch.setattr(Path, "write_bytes", forbidden)
    transfer = ci_record_download.Transfer()
    transfer.admitted()
    command = [
        sys.executable,
        "-c",
        "import sys,time; time.sleep(.1); sys.stdout.buffer.write(bytes(range(256))*1024); "
        "sys.stdout.flush(); sys.stderr.buffer.write(b'e'*262144); sys.stderr.flush(); "
        "time.sleep(.1); sys.stdout.buffer.write(b'end')",
    ]
    result = transfer.run(command, capture_output=True, check=True, timeout=10, text=False)
    assert result.stdout == bytes(range(256)) * 1024 + b"end"
    assert result.stderr == b"e" * 262144
    assert result.returncode == 0
    line = capsys.readouterr().err.strip()
    match = re.fullmatch(
        r"Record download: pool_wait=([\d.]+)s first_byte=([\d.]+)s last_byte=([\d.]+)s bytes=262147",
        line,
    )
    assert match is not None
    pool, first, last = map(float, match.groups())
    assert 0 <= pool < 1
    assert 0 < first < last


@pytest.mark.feature("test-record-client-timing")
def test_download_keeps_failure_output(capsys: pytest.CaptureFixture[str]) -> None:
    transfer = ci_record_download.Transfer()
    transfer.admitted()
    with pytest.raises(subprocess.CalledProcessError) as raised:
        transfer.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.buffer.write(b'part'); sys.stderr.write('bad'); sys.exit(7)",
            ],
            capture_output=True,
            check=True,
            timeout=10,
            text=False,
        )
    assert raised.value.returncode == 7
    assert raised.value.stdout == b"part"
    assert raised.value.stderr == b"bad"
    assert "bytes=4" in capsys.readouterr().err


@pytest.mark.feature("test-record-client-timing")
def test_download_timeout_kills_and_reaps_the_child(capsys: pytest.CaptureFixture[str]) -> None:
    transfer = ci_record_download.Transfer()
    transfer.admitted()
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        transfer.run(
            [sys.executable, "-c", "import sys,time; print('part',flush=True); time.sleep(30)"],
            capture_output=True,
            check=True,
            timeout=1,
            text=False,
        )
    assert raised.value.stdout == b"part\n"
    assert "bytes=5" in capsys.readouterr().err


@pytest.mark.feature("test-record-client-timing")
def test_observed_archive_admission_is_inside_the_existing_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager

    from scripts.ci_budget import rate_limit
    from scripts.swarm import github_reads

    events: list[str] = []

    class Transfer:
        def __init__(self) -> None:
            events.append("queued")

        def admitted(self) -> None:
            events.append("admitted")

        def run(self, command: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
            events.append("run")
            assert options == {"capture_output": True, "check": True, "timeout": 150, "text": False}
            return subprocess.CompletedProcess(command, 0, stdout=b"whole archive", stderr=b"")

    @contextmanager
    def limit(resource: str) -> Iterator[None]:
        assert resource == "github"
        events.append("acquired")
        yield
        events.append("released")

    monkeypatch.setattr(ci_record_download, "Transfer", Transfer)
    monkeypatch.setattr(github_reads.pool, "limit", limit)
    monkeypatch.setattr(github_reads, "_signed", lambda command, options: (command, options))
    monkeypatch.setattr(github_reads, "charge", lambda *args: None)
    result = rate_limit._run(["repos/x/actions/artifacts/1/zip"], 150, False, observe=True)
    assert result.stdout == b"whole archive"
    assert events == ["queued", "acquired", "admitted", "run", "released"]


@pytest.mark.feature("test-record-client-timing")
def test_only_the_planner_archive_request_opts_into_timing(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import ci_test_plan

    seen: list[tuple[list[str], dict[str, object]]] = []

    def api(args: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        seen.append((args, options))
        return subprocess.CompletedProcess(args, 0, stdout=b"bytes")

    monkeypatch.setattr(ci_test_plan, "gh_api", api)
    assert ci_test_plan._api("repos/x") == b"bytes"
    assert ci_test_plan._api("repos/x/actions/artifacts/1/zip") == b"bytes"
    assert seen == [
        (["repos/x"], {"timeout": 60}),
        (["repos/x/actions/artifacts/1/zip"], {"timeout": ci_test_plan.RECORD_S, "observe": True}),
    ]


@pytest.mark.feature("test-record-client-timing")
def test_first_byte_includes_the_signing_delay(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import time

    from scripts.ci_budget import rate_limit
    from scripts.swarm import github_reads

    original = ci_record_download.Transfer.run

    def signed(command: list[str], options: dict[str, object]) -> tuple[list[str], dict[str, object]]:
        time.sleep(0.1)
        return command, options

    def run(
        self: ci_record_download.Transfer,
        command: list[str],
        *,
        capture_output: bool,
        check: bool,
        timeout: float,
        text: bool,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        return original(
            self,
            [sys.executable, "-c", "print('archive')"],
            capture_output=capture_output,
            check=check,
            timeout=timeout,
            text=text,
            env=env,
        )

    monkeypatch.setattr(ci_record_download.Transfer, "run", run)
    monkeypatch.setattr(github_reads, "_signed", signed)
    monkeypatch.setattr(github_reads, "charge", lambda *args: None)
    result = rate_limit._run(["repos/x/actions/artifacts/1/zip"], 10, False, observe=True)
    assert result.stdout == b"archive\n"
    match = re.search(r"first_byte=([\d.]+)s", capsys.readouterr().err)
    assert match is not None and float(match[1]) >= 0.1
    assert github_reads.ADMISSION.get() is None
