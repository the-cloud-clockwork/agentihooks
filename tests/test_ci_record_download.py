from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import ci_record_download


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
