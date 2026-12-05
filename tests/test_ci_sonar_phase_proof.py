import os
import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.mark.feature("sonar-pr-jvm-quota")
@pytest.mark.parametrize(("event", "capped"), [("pull_request", True), ("push", False), ("workflow_dispatch", False)])
def test_only_pull_request_scans_size_jvm_processors_to_the_cpu_limit(tmp_path: Path, event: str, capped: bool) -> None:
    root = Path(__file__).resolve().parents[1]
    job = yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]["sonar"]
    step = next(step for step in job["steps"] if step.get("name") == "SonarQube Scan")
    version = job["env"]["SONAR_SCANNER_VERSION"]
    scanner = tmp_path / "toolcache" / "sonar-scanner-cli" / version / "linux-x64/bin/sonar-scanner"
    scanner.parent.mkdir(parents=True)
    scanner.write_text(
        '#!/usr/bin/env bash\nset -euo pipefail\nprintf "%s\\n" "$SONAR_SCANNER_JAVA_OPTS" > "$SCAN_OPTIONS"\n'
    )
    scanner.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.write_text('#!/usr/bin/env bash\nset -euo pipefail\nprintf "%s\\n" 7\n')
    python.chmod(0o755)
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env=os.environ
        | {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GITHUB_WORKSPACE": str(root),
            "GITHUB_EVENT_NAME": event,
            "RUNNER_TOOL_CACHE": str(tmp_path / "toolcache"),
            "RUNNER_TEMP": str(tmp_path),
            "SONAR_SCANNER_VERSION": version,
            "SONAR_SCANNER_JAVA_OPTS": step["env"]["SONAR_SCANNER_JAVA_OPTS"].replace(
                "${{ runner.temp }}", str(tmp_path)
            ),
            "ARGS": "",
            "SCAN_OPTIONS": str(tmp_path / "scanner-options"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    options = (tmp_path / "scanner-options").read_text().split()
    processors = [option for option in options if option.startswith("-XX:ActiveProcessorCount")]
    assert processors == (["-XX:ActiveProcessorCount=7"] if capped else [])
    assert "-Xmx3g" in options
    assert f"-Xlog:gc:file={tmp_path}/sonar-gc.log" in options
