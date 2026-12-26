import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from scripts.ci_lab import plant_proofs

STATIC = ("lint", "gate-script")


def main(environ: Mapping[str, str]) -> int:
    names = list(dict.fromkeys(environ["PLANTS"].split())) or list(STATIC)
    catalogue = {path.stem for path in plant_proofs.CATALOG.glob("*.json")}
    if unknown := [name for name in names if name not in catalogue]:
        print(f"no such plant in {plant_proofs.CATALOG}: {', '.join(unknown)}", file=sys.stderr)
        return 1
    with Path(environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write(f"matrix={json.dumps({'plant': names})}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(os.environ))
