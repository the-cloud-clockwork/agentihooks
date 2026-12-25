import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

from scripts.gate_protected import FROZEN

CANDIDATES = "tests/registry/FROZEN_CANDIDATES"


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], input=data, check=True, capture_output=True).stdout


def _require_frozen(root: Path, registry: dict[str, Any], path: str) -> None:
    base = root.resolve()
    target = (base / path).resolve()
    if path not in registry or target != base / path or not target.parent.is_relative_to(base):
        raise ValueError(f"Not a frozen gate file: {path}")


def announce(root: Path, gate_file: str, candidate: Path) -> str:
    registry_path = root / FROZEN
    registry = json.loads(registry_path.read_bytes())
    _require_frozen(root, registry, gate_file)
    content = candidate.read_bytes()
    blob = _git(root, "hash-object", "--stdin", data=content).decode().strip()
    stored = root / CANDIDATES / blob
    stored.parent.mkdir(exist_ok=True)
    stored.write_bytes(content)
    if registry[gate_file][-1:] != [blob]:
        registry[gate_file].append(blob)
    registry_path.write_text(json.dumps(registry, indent=2) + "\n")
    return blob


def land(root: Path, gate_file: str, blob: str, base: str = "origin/dev") -> None:
    registry = json.loads(_git(root, "show", f"{base}:{FROZEN}"))
    _require_frozen(root, registry, gate_file)
    if blob not in registry[gate_file]:
        raise ValueError(f"Candidate not announced for {gate_file}: {blob}")
    content = _git(root, "show", f"{base}:{CANDIDATES}/{blob}")
    if _git(root, "hash-object", "--stdin", data=content).decode().strip() != blob:
        raise ValueError(f"Stored candidate does not match announced blob: {blob}")
    (root / gate_file).write_bytes(content)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Announce exact frozen gate file bytes, then land them after the announcement merges."
    )
    actions = parser.add_subparsers(dest="action", required=True)
    announce_parser = actions.add_parser(
        "announce", help="Commit the registry and stored candidate in an announcement PR."
    )
    announce_parser.add_argument("gate_file")
    announce_parser.add_argument("candidate", type=Path)
    land_parser = actions.add_parser("land", help="Restore an accepted candidate from the integration branch.")
    land_parser.add_argument("gate_file")
    land_parser.add_argument("blob")
    land_parser.add_argument("--base", default="origin/dev")
    args = parser.parse_args(argv)
    root = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
    if args.action == "announce":
        print(announce(root, args.gate_file, args.candidate))
    else:
        land(root, args.gate_file, args.blob, args.base)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
