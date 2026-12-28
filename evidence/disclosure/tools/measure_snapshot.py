from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

PROFILES = ("engineer", "master", "cicd")
AGENTS = ("claude", "codex")


def file_size(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"status": "missing"}
    data = path.read_bytes()
    text = data.decode("utf-8")
    return {"status": "measured", "characters": len(text), "bytes": len(data), "lines": len(text.splitlines())}


def home_record(home: Path, agent: str) -> dict[str, Any]:
    from scripts.profiles.measure import static

    persona = "CLAUDE.md" if agent == "claude" else "AGENTS.md"
    rules = [
        {"file": path.relative_to(home).as_posix(), **file_size(path)} for path in sorted((home / "rules").glob("*.md"))
    ]
    result: dict[str, Any] = {"persona": file_size(home / persona), "rules": rules}
    try:
        result["breakdown"] = static(home)
    except (OSError, ValueError, KeyError) as exc:
        result["breakdown_missing"] = type(exc).__name__
    return result


def snapshot(
    source: Path,
    bundle: Path,
    label: str,
    code_ref: str,
    bundle_ref: str,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    profiles: tuple[str, ...] = PROFILES,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for profile in profiles:
        for agent in AGENTS:
            row: dict[str, Any] = {"profile": profile, "agent": agent}
            with tempfile.TemporaryDirectory(prefix="disclosure-baseline-") as temporary:
                scratch = Path(temporary)
                isolated_home = scratch / "home"
                isolated_home.mkdir()
                environment = {
                    "PATH": os.environ.get("PATH", ""),
                    "HOME": str(isolated_home),
                    "XDG_CONFIG_HOME": str(isolated_home / ".config"),
                    "GH_CONFIG_DIR": os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh")),
                    "PYTHONPATH": str(source),
                    "AGENTIHOOKS_BUNDLE_PATH": str(bundle),
                }
                command = [
                    sys.executable,
                    "-m",
                    "scripts.profiles.render",
                    "render",
                    profile,
                    "--target",
                    agent,
                    "--out",
                    str(scratch),
                ]
                result = run(command, cwd=source, env=environment, capture_output=True, text=True, timeout=120)
                row["command"] = [
                    "python",
                    "-m",
                    "scripts.profiles.render",
                    "render",
                    profile,
                    "--target",
                    agent,
                    "--out",
                    "SCRATCH",
                ]
                home = scratch / "profiles" / profile / agent
                if result.returncode:
                    row.update(status="missing", reason=f"source renderer exited {result.returncode}")
                elif not home.is_dir():
                    row.update(status="missing", reason="source renderer did not produce the expected profile home")
                else:
                    row.update(status="measured", **home_record(home, agent))
            rows.append(row)
    return {"label": label, "code_ref": code_ref, "bundle_ref": bundle_ref, "profiles": rows}


def installed_files(home: Path) -> dict[str, Any]:
    files = [home / ".claude" / "CLAUDE.md", home / ".codex" / "AGENTS.md"]
    rules = sorted((home / ".claude" / "rules").glob("*.md"))
    rendered = sorted((home / ".agentihooks" / "profiles" / ".homes").glob("*/current/claude/CLAUDE.md"))
    return {
        "label": "installed worker files",
        "files": [
            {"file": "~/" + path.relative_to(home).as_posix(), **file_size(path)}
            for path in [*files, *rules, *rendered]
        ],
        "rule_files": len(rules),
        "profile_home_matches": len(rendered),
        "copilot": "Excluded by the operator on 28 December 2026",
    }


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    parser = argparse.ArgumentParser(description="Count static rendered source sizes without launching a harness.")
    parser.add_argument("--profiles", nargs="+", default=list(PROFILES))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--label")
    parser.add_argument("--code-ref")
    parser.add_argument("--bundle-ref")
    parser.add_argument("--installed-home", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.installed_home:
        result = installed_files(args.installed_home)
    else:
        if not all((args.source, args.bundle, args.label, args.code_ref, args.bundle_ref)):
            parser.error("source, bundle, label, code-ref and bundle-ref are required for a source snapshot")
        result = snapshot(
            args.source.resolve(),
            args.bundle.resolve(),
            args.label,
            args.code_ref,
            args.bundle_ref,
            profiles=tuple(args.profiles),
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
