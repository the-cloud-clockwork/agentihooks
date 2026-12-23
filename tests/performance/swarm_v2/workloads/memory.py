"""Memory heavy workload: each child process holds a touched buffer of the given size."""

import argparse
import subprocess
import sys
import time
from pathlib import Path

PAGE = 4096
RELEASE_LIMIT = 60.0


def hold(mib: int, seconds: float, release: Path | None = None) -> None:
    buffer = bytearray(mib << 20)
    buffer[::PAGE] = b"\x01" * len(range(0, len(buffer), PAGE))
    time.sleep(seconds)
    deadline = time.monotonic() + RELEASE_LIMIT
    while release and not release.exists() and time.monotonic() < deadline:
        time.sleep(0.05)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--children", type=int, required=True)
    parser.add_argument("--mib", type=int, default=256)
    parser.add_argument("--hold", type=float, default=2.0)
    parser.add_argument("--release", type=Path)
    parser.add_argument("--child", action="store_true")
    args = parser.parse_args()
    if args.child:
        hold(args.mib, args.hold, args.release)
        return 0
    command = [sys.executable, __file__, "--children", "0", "--mib", str(args.mib), "--hold", str(args.hold), "--child"]
    if args.release:
        command += ["--release", str(args.release)]
    children = [subprocess.Popen(command) for _ in range(args.children)]
    return max((child.wait() for child in children), default=0)


if __name__ == "__main__":
    sys.exit(main())
