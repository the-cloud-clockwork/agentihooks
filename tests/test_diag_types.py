import subprocess
from pathlib import Path

FILES = [
    "scripts/hive/both_stores.py",
    "tests/events/test_hive_both_stores.py",
    "scripts/events/state_copy.py",
    "scripts/events/nats.py",
    "scripts/hive/server.py",
]


def test_print_the_type_errors_of_the_new_files() -> None:
    done = subprocess.run(["basedpyright", *FILES], cwd=Path(__file__).parents[1], capture_output=True, text=True)
    lines = [line for line in done.stdout.splitlines() if " - error" in line or "errors" in line]
    raise AssertionError("\n".join(lines)[-9000:])
