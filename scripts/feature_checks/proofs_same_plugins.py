import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from scripts import ci_test_plugins


def _arguments(source: Path, command: str) -> list[str]:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        capture = root / "pytest-args.json"
        binary = root / "python"
        binary.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "module = sys.argv[2]\n"
            "if module == 'scripts.ci_cpu_quota':\n"
            "    print(1)\n"
            "elif module == 'scripts.ci_test_plugins':\n"
            "    os.execv(sys.executable, [sys.executable, '-m', module])\n"
            "elif sys.argv[1] == '-c' or module == 'pytest':\n"
            "    Path(os.environ['PLUGIN_CAPTURE']).write_text(json.dumps(sys.argv[3:]))\n"
            "elif module != 'scripts.ci_proof_outcome':\n"
            "    raise SystemExit(2)\n"
        )
        binary.chmod(0o755)
        subprocess.run(
            ["bash", "-e", "-c", command],
            cwd=source,
            env={
                "PATH": f"{root}:/usr/bin:/bin",
                "PYTHONPATH": str(source),
                "TEST_PATHS": "tests/ci/test_pytest_plugins.py",
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "RUNNER_TEMP": directory,
                "PLUGIN_CAPTURE": str(capture),
            },
            capture_output=True,
            check=True,
            timeout=10,
        )
        return json.loads(capture.read_text())


def check() -> bool:
    from scripts.swarm import fresh_proof

    source = fresh_proof.SOURCE
    try:
        options = ci_test_plugins.plugin_args(source / ".github/workflows/test.yml")
        expected = [value for flag, value in zip(options, options[1:]) if flag == "-p" and value.startswith("no:")]
        for name in ("proofs", "dev-short"):
            workflow = yaml.safe_load((source / f".github/workflows/{name}.yml").read_text())
            if name == "proofs":
                dispatch = workflow["jobs"]["tests-one"]["with"]["command"]
                if json.loads(re.sub(r"\$\{\{.*?\}\}", "null", dispatch))["job"] != "proofs/focused-tests":
                    return False
            if not any(
                step.get("uses") == "./.github/jobs/proofs/focused-tests"
                for job in workflow["jobs"].values()
                for step in job.get("steps", [])
            ):
                return False
        action = yaml.safe_load((source / ".github/jobs/proofs/focused-tests/action.yml").read_text())
        command = next(step["run"] for step in action["runs"]["steps"] if step.get("name") == "Run selected tests")
        args = _arguments(source, command)
        actual = [value for flag, value in zip(args, args[1:]) if flag == "-p" and value.startswith("no:")]
        return (
            actual == expected
            and [value for value in args if value.startswith("--timeout")]
            == ["--timeout=60", "--timeout-method=thread"]
            and any(flag == "-p" and value == "tests.ci_leg_evidence" for flag, value in zip(args, args[1:]))
        )
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError, yaml.YAMLError):
        return False
