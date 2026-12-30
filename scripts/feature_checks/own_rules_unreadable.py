import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import yaml

CAUSE = "Syntax error in planted.py: node was unexpected"
CONDITION = "always() && (steps.static.outputs.held == 'true' || steps.static.outcome == 'failure')"


def _workspace(root: Path) -> None:
    scripts = root / "grader/.github/scripts"
    scripts.mkdir(parents=True)
    (root / "bin").mkdir()
    report = {"results": [], "errors": [{"type": "Syntax error", "path": "planted.py", "message": CAUSE}]}
    (scripts / "semgrep-parallel.sh").write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\ncat > \"$RUNNER_TEMP/semgrep.json\" <<'R'\n"
        f"{json.dumps(report)}\nR\necho '{CAUSE}' >&2\nexit 3\n"
    )
    for name, body in {
        "git": 'if [[ "$*" == *"rev-parse HEAD" ]]; then echo base; fi\n',
        "python": "exit 0\n",
    }.items():
        binary = root / "bin" / name
        binary.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{body}")
        binary.chmod(0o755)


def _held(root: Path, command: str, hold: dict[str, Any]) -> bool:
    _workspace(root)
    env = {
        "PATH": f"{root / 'bin'}:{os.defpath}",
        "RUNNER_TEMP": str(root),
        "GITHUB_WORKSPACE": str(root),
        "GITHUB_OUTPUT": str(root / "output"),
        "GITHUB_STEP_SUMMARY": str(root / "summary"),
        "TEST_RULES": "",
        "TIMEOUT": "30",
    }
    ran = subprocess.run(["bash", "-e", "-c", command], cwd=root, env=env, capture_output=True, text=True, timeout=10)
    if ran.returncode or "held=true" not in (root / "output").read_text().splitlines():
        return False
    if not any(line.startswith("::error title=own-rules::") and CAUSE in line for line in ran.stderr.splitlines()):
        return False
    if CAUSE not in (root / "summary").read_text() or hold.get("if") != CONDITION:
        return False
    return (
        subprocess.run(["bash", "-e", "-c", hold["run"]], cwd=root, env=env, capture_output=True, timeout=10).returncode
        != 0
    )


def check() -> bool:
    from scripts.swarm import fresh_proof

    try:
        workflow = yaml.safe_load((fresh_proof.SOURCE / ".github/workflows/proofs.yml").read_text())
        steps = workflow["jobs"]["branch-own-rules"]["steps"]
        command = next(step["run"] for step in steps if step.get("id") == "static")
        with TemporaryDirectory() as directory:
            return _held(Path(directory), command, steps[-1])
    except (OSError, KeyError, TypeError, StopIteration, subprocess.SubprocessError, yaml.YAMLError):
        return False
