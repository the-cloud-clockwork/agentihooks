import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / ".github/coverage/sonar-phase-proof.sh"
pytestmark = pytest.mark.feature("sonar-same-input-phase-proof")


def test_the_probe_changes_only_jvm_processor_reporting(tmp_path: Path) -> None:
    scanner = tmp_path / "scanner"
    scanner.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'printf "%s\\n" "$SONAR_SCANNER_JAVA_OPTS" >> options\n'
        'printf "%s\\n" "$*" >> arguments\n'
    )
    scanner.chmod(0o755)
    env = os.environ | {
        "SCANNER": str(scanner),
        "SONAR_SOURCE_SHA": "source-revision",
        "SONAR_THREADS": "2",
        "SONAR_SCANNER_JAVA_OPTS": "-Xmx3g",
        "SONAR_PR": "dispatch-phase-proof",
    }
    for mode in ("control", "quota"):
        result = subprocess.run(
            ["bash", str(SCRIPT), "scan", mode],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    options = (tmp_path / "options").read_text().splitlines()
    arguments = (tmp_path / "arguments").read_text().splitlines()
    assert options == ["-Xmx3g", "-Xmx3g -XX:ActiveProcessorCount=2"]
    assert arguments[0] == arguments[1]
    assert "-Dsonar.python.analysis.threads=2" in arguments[0]
    assert "-Dsonar.pullrequest.key=dispatch-phase-proof" in arguments[0]


def test_the_probe_rejects_changed_analysis_results(tmp_path: Path) -> None:
    control = json.dumps({"gate": {"status": "OK"}, "coverage": "90"})
    (tmp_path / "control.json").write_text(control)
    (tmp_path / "quota.json").write_text(control)
    result = subprocess.run(
        ["bash", str(SCRIPT), "compare"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    (tmp_path / "quota.json").write_text(json.dumps({"gate": {"status": "OK"}, "coverage": "80"}))
    result = subprocess.run(
        ["bash", str(SCRIPT), "compare"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0


def test_exact_task_reads_use_the_scan_token_and_findings_use_the_read_token(tmp_path: Path) -> None:
    curl = tmp_path / "curl"
    curl.write_text("""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> calls
case "${!#}" in
  */ce/task?*) printf '%s\\n' '{"task":{"status":"SUCCESS","analysisId":"analysis"}}' ;;
  */qualitygates/project_status?*) printf '%s\\n' '{"projectStatus":{"status":"OK","conditions":[]}}' ;;
  */measures/component?*) printf '%s\\n' '{"component":{"measures":[]}}' ;;
  */issues/search?*) printf '%s\\n' '{"issues":[],"paging":{"total":0}}' ;;
  */hotspots/search?*) printf '%s\\n' '{"hotspots":[],"paging":{"total":0}}' ;;
  */project_analyses/search?*) printf '%s\\n' '{"analyses":[{"key":"base","revision":"base"}]}' ;;
  */qualityprofiles/search?*) printf '%s\\n' '{"profiles":[{"key":"profile","activeRuleCount":1}]}' ;;
  *) exit 1 ;;
esac
""")
    curl.chmod(0o755)
    git = tmp_path / "git"
    git.write_text('#!/usr/bin/env bash\nset -euo pipefail\nprintf "%s\\n" source-revision\n')
    git.chmod(0o755)
    (tmp_path / ".scannerwork").mkdir()
    (tmp_path / ".scannerwork/report-task.txt").write_text("ceTaskId=task\n")
    (tmp_path / "control-before-base.json").write_text('{"analyses":[{"key":"base"}]}')
    (tmp_path / "coverage.xml").write_text("<coverage/>\n")
    (tmp_path / "sonar-project.properties").write_text("sonar.projectKey=agentihooks\n")
    result = subprocess.run(
        ["bash", str(SCRIPT), "snapshot", "control"],
        cwd=tmp_path,
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "SONAR_TOKEN": "scan-sentinel",
            "SONAR_READ_TOKEN": "browse-sentinel",
            "SONAR_PR": "dispatch-phase-proof",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    for call in calls:
        if "/ce/task?" in call or "/qualitygates/project_status?" in call:
            assert "Bearer scan-sentinel" in call
        else:
            assert "Bearer browse-sentinel" in call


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
    python.write_text('#!/usr/bin/env bash\nset -euo pipefail\nprintf "%s\\n" 2\n')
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
    options = (tmp_path / "scanner-options").read_text()
    assert ("-XX:ActiveProcessorCount=2" in options) is capped
    assert "-Xmx3g" in options
