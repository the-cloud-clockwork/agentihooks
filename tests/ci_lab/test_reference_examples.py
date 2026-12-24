import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGES = [ROOT / "docs" / "reference" / name for name in ("ci-lab.md", "ci-lab-node-cache.md", "lab-shadow.md")]
BLOCK = r"((?:(?!```).*\n)+)```$"
PAIR = re.compile(rf"^```bash\n(?=python ){BLOCK}\n+```(?:text|json)\n{BLOCK}", re.MULTILINE)
SHELL = ("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", 'python() { "$0" "$@"; }; eval "$1"')


def drifted(text: str) -> list[str]:
    """Run each python example that a text or json block follows and list those that fail or print anything else."""
    found: list[str] = []
    for command, quoted in PAIR.findall(text):
        ran = subprocess.run([*SHELL, sys.executable, command], cwd=ROOT, capture_output=True, text=True, check=False)
        if ran.returncode or ran.stdout != quoted:
            found.append(f"{command}exit {ran.returncode}, printed:\n{ran.stdout}{ran.stderr}quoted:\n{quoted}")
    return found


@pytest.mark.feature("lab-reference-example-output")
def test_every_quoted_example_output_is_what_the_code_prints() -> None:
    text = "\n".join(page.read_text() for page in PAGES)
    commands = "".join(command for command, _ in PAIR.findall(text))
    for checked in ("metrics.observe_load(", "static_gates --root . \\\n", "static_gates --root . --ci-only\n"):
        assert checked in commands
    assert drifted(text) == []


@pytest.mark.feature("lab-reference-example-output")
def test_a_quoted_output_the_command_does_not_print_is_named() -> None:
    examples = {
        "python -c 'print(1)' | cat": "1",
        "python -c 'print(2)'": "3",
        "python -c 'print(4); raise SystemExit(5)' | cat": "4",
    }
    page = "\n\n".join(f"```bash\n{command}\n```\n\n```text\n{quoted}\n```" for command, quoted in examples.items())
    assert [entry.partition("\n")[0] for entry in drifted(page)] == list(examples)[1:]
