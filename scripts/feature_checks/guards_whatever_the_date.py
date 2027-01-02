"""Live check that the guards fire whatever the date. With the clock of the check set to 1 January 2032, years past
9 January 2027, every condition file of every loaded layer is still in the scan, a guard of the package refuses a
call and lets a harmless one through, and the loaded bundle's guard on GitHub rules refuses a call."""

import json
import socket
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

AHEAD_S = 1_956_528_000.0
SECONDS = 30
PACKAGE_ROLE = "planner"
PACKAGE_GUARD = "no_code_edits.py"
BUNDLE_GUARD = "github_rules_guard.py"
OUTSIDE = "/srv/guards-whatever-the-date/outside.py"
INSIDE = "guards-whatever-the-date.txt"
DELETION = "gh api graphql -f query='mutation { deleteRepository(input: {}) { clientMutationId } }'"


def _runner() -> Any:
    from hooks.context import conditions

    return cast(Any, conditions)


@contextmanager
def clock_ahead() -> Generator[None]:
    """Run the block with the clock at AHEAD_S."""
    real = time.time
    time.time = lambda: AHEAD_S
    try:
        yield
    finally:
        time.time = real


def _layers() -> list[tuple[str, Path]]:
    runner = _runner()
    layers, _probed = runner.layer_dirs(runner.profile_chain.read_state())
    return [(source, directory) for source, directory in layers if directory.is_dir()]


def _key(name: str) -> str:
    try:
        return str(_runner().parse_filename(name)["key"])
    except ValueError:
        return ""


def scanned() -> dict[str, list[str]]:
    """Each loaded layer's condition files that the scan takes with the clock years ahead."""
    runner = _runner()
    with clock_ahead():
        return {
            f"{source} {directory}": sorted(entry["file"] for entry in runner.scan_layers([(source, directory)])[0])
            for source, directory in _layers()
        }


def unscanned() -> list[str]:
    """The condition files of the loaded layers that the scan leaves out with the clock years ahead."""
    runner = _runner()
    left: list[str] = []
    with clock_ahead():
        for source, directory in _layers():
            entries, _invalid = runner.scan_layers([(source, directory)])
            keys = {entry["key"] for entry in entries}
            names = sorted(path.name for path in directory.iterdir() if path.is_file())
            left += [
                str(directory / name)
                for name in names
                if not runner.is_ignored(name) and _key(name) and _key(name) not in keys
            ]
    return left


def _codes(source: str, folder: Path, guard: str, call: dict[str, Any]) -> list[int | None]:
    runner = _runner()
    with clock_ahead():
        entries, _invalid = runner.scan_layers([(source, folder)])
    guards = [entry for entry in entries if runner.short_name(entry["file"]) == guard]
    return [runner.execute(entry, "pre", call, SECONDS).get("returncode") for entry in guards]


def package_guard() -> dict[str, list[int | None]]:
    """How the package's guard on code edits of a planner answers an edit outside the scratchpad and one inside."""
    runner = _runner()
    folder = runner.profile_chain.BUILT_IN_PROFILES / "package" / "roles" / PACKAGE_ROLE / ".claude" / "conditions"
    source = f"profile:{PACKAGE_ROLE}"
    with TemporaryDirectory() as cwd:

        def answer(path: str) -> list[int | None]:
            call = {"tool_name": "Write", "cwd": cwd, "tool_input": {"file_path": path, "content": ""}}
            return _codes(source, folder, PACKAGE_GUARD, call)

        return {"refused": answer(OUTSIDE), "passed": answer(str(Path.home() / "scratchpad" / INSIDE))}


def bundle_guard() -> list[int | None]:
    """How each loaded bundle's guard on GitHub rules answers the deletion of a repository; empty with none loaded."""
    codes: list[int | None] = []
    with TemporaryDirectory() as cwd:
        call = {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": DELETION}}
        for source, directory in _layers():
            if source == "bundle":
                codes += _codes(source, directory, BUNDLE_GUARD, call)
    return codes


def fires() -> bool:
    """Whether every loaded condition is scanned and the guards refuse with the clock years ahead."""
    package = package_guard()
    return not unscanned() and package == {"refused": [2], "passed": [0]} and all(code == 2 for code in bundle_guard())


def report() -> dict[str, Any]:
    return {
        "machine": socket.gethostname(),
        "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "clock_of_the_check": datetime.fromtimestamp(AHEAD_S, timezone.utc).isoformat(timespec="seconds"),
        "scanned": scanned(),
        "unscanned": unscanned(),
        "package_guard": package_guard(),
        "bundle_guard": bundle_guard(),
        "fires": fires(),
    }


def main() -> int:
    found = report()
    print(json.dumps(found, indent=2))
    return 0 if found["fires"] else 1


if __name__ == "__main__":
    sys.exit(main())
