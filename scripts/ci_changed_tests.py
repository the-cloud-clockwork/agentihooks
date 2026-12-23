import argparse
import json
import subprocess
from pathlib import Path

from scripts.ci_mutation.__main__ import branch_tests


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        changed = branch_tests(Path.cwd(), args.base, "HEAD")
    except (OSError, subprocess.SubprocessError, SyntaxError, UnicodeError) as error:
        print(f"::warning::Cannot list changed tests; keeping retries: {error}")
        changed = ()
    args.out.write_text(json.dumps(changed) + "\n")
    for nodeid in changed:
        print(nodeid)


if __name__ == "__main__":
    main()
