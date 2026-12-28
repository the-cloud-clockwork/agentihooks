from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    from scripts.profiles import injections

    parser = argparse.ArgumentParser(description="Measure hook deliveries using the canonical transcript grouping.")
    injections.add_arguments(parser)
    return injections.main(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
