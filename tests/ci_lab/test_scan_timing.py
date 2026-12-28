import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts.ci_lab import scan_timing


@pytest.mark.feature("lab-baseline-scan-timing")
@pytest.mark.parametrize("code", [0, 1, 2])
def test_a_profiled_scan_keeps_its_arguments_streams_and_status(tmp_path: Path, code: int) -> None:
    tools = tmp_path / "tools with spaces"
    tools.mkdir()
    scanner = tools / "semgrep"
    scanner.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'printf "%s\\n" "$@" > "$RUNNER_TEMP/arguments"\n'
        'printf \'{"time":{"profiling_times":{"config_time":1.5,"core_time":4.25}}}\' '
        '> "$RUNNER_TEMP/semgrep.json"\n'
        'echo findings\necho diagnostic >&2\nexit "$SCAN_EXIT"\n'
    )
    scanner.chmod(0o755)
    path = scan_timing.instrument(tmp_path, f"{tools}:{os.defpath}")
    args = ["scan", "--strict", "--config", "rules with spaces", "--baseline-commit", "known-base"]
    args.append(f"--json-output={tmp_path / 'semgrep.json'}")
    run = subprocess.run(
        [str(Path(path.split(os.pathsep)[0]) / "semgrep"), *args],
        env={**os.environ, "RUNNER_TEMP": str(tmp_path), "SCAN_EXIT": str(code)},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert (run.returncode, run.stdout, run.stderr) == (code, "findings\n", "diagnostic\n")
    assert (tmp_path / "arguments").read_text().splitlines() == [*args, "--time"]
    measured = scan_timing.report(tmp_path, 3.0, 1)
    assert measured["preparation_seconds"] == 3.0
    assert measured["rule_loading_seconds"] == 1.5
    assert measured["scan_seconds"] == 4.25
    assert measured["slots"] == 1
    assert measured["profiled_scans"] == 1
    cpu = measured["cpu_seconds"]
    assert cpu is not None and cpu >= 0


@pytest.mark.feature("lab-baseline-scan-timing")
def test_scan_profiles_count_every_retry_and_helper_scan(tmp_path: Path) -> None:
    for suffix, config, core, user, system in [("a", 1.5, 4.25, 2.0, 0.5), ("b", 0.5, 3.0, 1.0, 0.25)]:
        (tmp_path / f"scan-profile.{suffix}.json").write_text(json.dumps({"config_time": config, "core_time": core}))
        (tmp_path / f"scan-time.{suffix}.json").write_text(
            json.dumps({"real_seconds": 10.0, "user_seconds": user, "system_seconds": system})
        )
    measured = scan_timing.report(tmp_path, 2.0, 1)

    assert measured["rule_loading_seconds"] == 2.0
    assert measured["scan_seconds"] == 7.25
    assert measured["cpu_seconds"] == 3.75
    assert measured["command_seconds"] == 20.0
    assert measured["profiled_scans"] == 2


@pytest.mark.feature("lab-baseline-scan-timing")
def test_a_scan_without_a_time_report_is_unknown_instead_of_zero(tmp_path: Path) -> None:
    measured = scan_timing.report(tmp_path, 2.0, 1)

    assert measured["rule_loading_seconds"] is None
    assert measured["scan_seconds"] is None
    assert measured["cpu_seconds"] is None
    assert measured["profiled_scans"] == 0


@pytest.mark.feature("lab-baseline-scan-timing")
@pytest.mark.parametrize("missing", [None, "not json", "null"])
def test_missing_or_malformed_attempt_profiles_make_the_unit_phases_unknown(
    tmp_path: Path, missing: str | None
) -> None:
    for suffix in ("a", "b"):
        (tmp_path / f"scan-time.{suffix}.json").write_text(
            '{"real_seconds":10.0,"user_seconds":2.0,"system_seconds":0.5}'
        )
    (tmp_path / "scan-profile.a.json").write_text('{"config_time":1.5,"core_time":4.25}')
    if missing is not None:
        (tmp_path / "scan-profile.b.json").write_text(missing)

    measured = scan_timing.report(tmp_path, 2.0, 1)

    assert measured["commands"] == 2
    assert measured["profiled_scans"] == 1
    assert measured["rule_loading_seconds"] is None
    assert measured["scan_seconds"] is None
    assert measured["cpu_seconds"] == 5.0


@pytest.mark.feature("lab-baseline-scan-timing")
def test_a_retry_that_writes_no_report_never_reuses_the_previous_profile(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    scanner = tools / "semgrep"
    scanner.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'if [[ "$SCAN_WRITE" == yes ]]; then\n'
        '  echo \'{"time":{"profiling_times":{"config_time":1.5,"core_time":4.25}}}\' '
        '> "$RUNNER_TEMP/semgrep.json"\nfi\n'
        'echo findings\necho diagnostic >&2\nexit "$SCAN_EXIT"\n'
    )
    scanner.chmod(0o755)
    path = scan_timing.instrument(tmp_path, f"{tools}:{os.defpath}")
    executable = str(Path(path.split(os.pathsep)[0]) / "semgrep")
    for write, code in [("yes", 0), ("no", 2)]:
        run = subprocess.run(
            [executable, "scan", f"--json-output={tmp_path / 'semgrep.json'}"],
            env={**os.environ, "RUNNER_TEMP": str(tmp_path), "SCAN_WRITE": write, "SCAN_EXIT": str(code)},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert (run.returncode, run.stdout, run.stderr) == (code, "findings\n", "diagnostic\n")

    measured = scan_timing.report(tmp_path, 2.0, 1)

    assert measured["commands"] == 2
    assert measured["profiled_scans"] == 1
    assert measured["rule_loading_seconds"] is None
    assert measured["scan_seconds"] is None
