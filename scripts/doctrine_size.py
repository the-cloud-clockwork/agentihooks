"""Measure each package manifesto and rule and keep their shrink only size baseline."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCTRINE = ROOT / "profiles" / "package"
BASELINE = ROOT / "tests" / "DOCTRINE_SIZE_BASELINE.json"
FOLDERS = ("manifestos", "rules")


def measure(root: Path = DOCTRINE) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for folder in FOLDERS:
        for path in sorted((root / folder).glob("*.md")):
            sizes[f"{folder}/{path.name}"] = len(path.read_text())
    return sizes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="doctrine_size")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    sizes = measure()
    for name, chars in sorted(sizes.items(), key=lambda item: -item[1]):
        print(f"{chars:>8,}  {name}")
    print(f"{sum(sizes.values()):>8,}  total")
    if args.write:
        BASELINE.write_text(json.dumps(sizes, indent=2) + "\n")
        print(f"wrote {BASELINE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
