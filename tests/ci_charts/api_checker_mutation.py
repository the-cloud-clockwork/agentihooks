import ast
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
MUTANTS = (
    ("singleton-condition", "rollout_spec_problems", 'spec.get("replicas") == 1', 'spec.get("replicas") != 1'),
    ("strategy-type", "rollout_spec_problems", '"type": "RollingUpdate"', '"type": "Recreate"'),
    ("positive-surge", "rollout_spec_problems", '"maxSurge": 0', '"maxSurge": 1'),
    ("zero-unavailable", "rollout_spec_problems", '"maxUnavailable": 1', '"maxUnavailable": 0'),
    (
        "accept-booleans",
        "rollout_spec_problems",
        ' or any(type(value) is not int for value in strategy["rollingUpdate"].values())',
        "",
    ),
    (
        "accept-singleton-fault",
        "rollout_spec_problems",
        'return [f"{label} singleton strategy is {strategy}, expected numeric zero surge and one unavailable"]',
        "return []",
    ),
    ("accept-multiple-strategy", "rollout_spec_problems", 'elif "strategy" in spec:', "elif False:"),
    (
        "accept-multiple-fault",
        "rollout_spec_problems",
        'return [f"{label} multiple replica strategy must be absent"]',
        "return []",
    ),
    ("omit-third-replica", "rollout_problems", "(1, 2, 3)", "(1, 2)"),
    ("accept-render-failure", "rollout_problems", "if result.returncode else", "if False else"),
    ("accept-replica-count", "rollout_problems", 'if spec.get("replicas") != replicas:', "if False:"),
    ("omit-strategy-check", "rollout_problems", "found += rollout_spec_problems(label, spec)", "found += []"),
)


def run_cases(folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-c",
            str(folder / "pytest.ini"),
            f"--confcutdir={folder}",
            str(folder / "test_swarm_chart_api.py"),
            "-k",
            "rollout_checker",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


def main() -> None:
    source = (TESTS / "chart_api.py").read_text()
    bodies = {
        node.name: ast.get_source_segment(source, node)
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef)
    }
    with tempfile.TemporaryDirectory(prefix="api-checker-mutation-", dir=os.environ["RUNNER_TEMP"]) as temporary:
        folder = Path(temporary)
        for name in ("chart_api.py", "chart_ledger_rollout.py", "test_swarm_chart_api.py"):
            shutil.copyfile(TESTS / name, folder / name)
        (folder / "pytest.ini").write_text("[pytest]\nmarkers =\n    unit\n    feature(id)\n")
        baseline = run_cases(folder)
        assert baseline.returncode == 0, baseline.stdout + baseline.stderr
        print("checker baseline: " + baseline.stdout.strip(), flush=True)
        for name, function, needle, replacement in MUTANTS:
            body = bodies[function]
            assert body is not None and body.count(needle) == 1, name
            mutated = source.replace(body, body.replace(needle, replacement))
            (folder / "chart_api.py").write_text(mutated)
            result = run_cases(folder)
            assert result.returncode == 1 and " failed" in result.stdout, name + result.stdout + result.stderr
            print(f"KILLED checker mutant {name}", flush=True)
        print(f"checker mutants: {len(MUTANTS)} killed, 0 survived", flush=True)


if __name__ == "__main__":
    main()
