import argparse
import json
import os
import subprocess
import sys
import tomllib
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

SOURCE = Path(__file__).resolve().parents[2]
TARGETS = ("claude", "codex")
WIRED = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PreCompact")
HOOKS = {"claude": ".claude/settings.json", "codex": ".codex/hooks.json"}
STRIPPED = ("AGENTIHOOKS_", "CLAUDE", "CODEX", "COPILOT", "XDG_")
SESSION = "f1257000-0000-4000-8000-00000000c0de"
BRIEF = "agentihooks compaction brief"
PROBE = (
    "import sys; from scripts.feature_checks import compaction_first_install as feature; sys.exit(not feature.held())"
)


def _commands(hooks: Any, event: str) -> list[str]:
    none: list[Any] = []
    groups: list[Any] = (hooks.get(event) if hooks else None) or none
    found: list[str] = []
    for group in groups:
        listed: list[Any] = group.get("hooks") or none
        found += [str(hook.get("command") or "") for hook in listed]
    return found


def _read(read: dict[str, tuple[object, object]], hooks: Any, runs: Callable[[str], bool]) -> list[str]:
    values = [
        f"{name} is {value!r}, not {wanted!r}"
        for name, (value, wanted) in read.items()
        if value != wanted or type(value) is not type(wanted)
    ]
    return values + [
        f"no agentihooks hook runs at {event}" for event in WIRED if not any(map(runs, _commands(hooks, event)))
    ]


def _claude(root: Path, limit: int) -> list[str]:
    from scripts import compaction_limit

    window = limit * 1000 + compaction_limit.RESERVE
    doc: Any = json.loads((root / HOOKS["claude"]).read_text())
    env: Any = doc.get("env") or {}
    read: dict[str, tuple[object, object]] = {
        "autoCompactWindow": (doc.get("autoCompactWindow"), window),
        "env CLAUDE_CODE_AUTO_COMPACT_WINDOW": (env.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW"), str(window)),
        "env DISABLE_AUTO_COMPACT": (env.get("DISABLE_AUTO_COMPACT"), "0"),
        "idleCompaction": (doc.get("idleCompaction"), False),
    }
    return _read(read, doc.get("hooks"), lambda command: command.endswith(" -m hooks"))


def _wrapper(command: str) -> bool:
    path = Path(command.removesuffix(" PreToolUse").strip('"'))
    return path.is_file() and "-m hooks" in path.read_text()


def _codex(root: Path, limit: int) -> list[str]:
    doc: Any = tomllib.loads((root / ".codex/config.toml").read_text())
    features: Any = doc.get("features") or {}
    wired: Any = json.loads((root / HOOKS["codex"]).read_text())
    read: dict[str, tuple[object, object]] = {
        "model_auto_compact_token_limit": (doc.get("model_auto_compact_token_limit"), limit * 1000),
        "features.hooks": (features.get("hooks"), True),
    }
    return _read(read, wired.get("hooks"), _wrapper)


READERS = {"claude": _claude, "codex": _codex}


def faults(root: Path, target: str, limit: int) -> list[str]:
    try:
        found = READERS[target](root, limit)
    except (OSError, ValueError, AttributeError, TypeError) as error:
        found = [f"the install cannot be read: {error}"]
    return [f"{target}: {fault}" for fault in found]


def _hook(root: Path, command: str, **event: object) -> str:
    kept = {name: value for name, value in os.environ.items() if not name.startswith(STRIPPED)}
    payload = json.dumps({"session_id": SESSION, "cwd": str(root), "transcript_path": "", **event})
    done = subprocess.run(
        ["bash", "-c", command],
        input=payload,
        env={**kept, "HOME": str(root)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return done.stdout + done.stderr


def gate(root: Path, target: str) -> list[str]:
    hooks = json.loads((root / HOOKS[target]).read_text()).get("hooks")
    start, tool = (_commands(hooks, event)[0] for event in ("SessionStart", "PreToolUse"))

    def call(command: str) -> str:
        event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
        return _hook(root, tool, **event)

    _hook(root, start, hook_event_name="SessionStart", source="startup")
    refused_before = BRIEF in call("git status")
    _hook(root, start, hook_event_name="SessionStart", source="compact")
    refused_after = BRIEF in call("git status")
    call(BRIEF)
    found = {
        "a tool call is refused before any compaction": refused_before,
        "a tool call is not refused after a compaction": not refused_after,
        "a tool call is still refused after the brief": BRIEF in call("git status"),
    }
    return [f"{target}: {fault}" for fault, holds in found.items() if holds]


def held() -> bool:
    from hooks import config
    from scripts import install
    from scripts.targets import get_adapter

    root, limit = Path.home(), config.DEFAULT_AUTO_COMPACT_AT
    default = install.PROFILES_DIR / "default"
    render: Any = import_module("scripts.native_settings").native_settings
    for target in TARGETS:
        adapter: Any = get_adapter(target)
        adapter.write_settings(render(target, [("default", default)] if default.is_dir() else [], None, _silent))
    clean = [fault for target in TARGETS for fault in faults(root, target, limit)]
    settings = root / HOOKS["claude"]
    settings.write_text(json.dumps({**json.loads(settings.read_text()), "idleCompaction": True}))
    return not clean and faults(root, "claude", limit) == ["claude: idleCompaction is True, not False"]


def _silent(_line: str) -> None:
    return None


def check() -> bool:
    kept = {name: value for name, value in os.environ.items() if not name.startswith(STRIPPED)}
    with TemporaryDirectory() as home:
        environ = {**kept, "HOME": home, "PYTHONPATH": str(SOURCE), "AGENTIHOOKS_MCP_SUPERVISOR": "none"}
        done = subprocess.run(
            [sys.executable, "-c", PROBE], cwd=SOURCE, env=environ, capture_output=True, timeout=120, check=False
        )
        return done.returncode == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.feature_checks.compaction_first_install",
        description="Read what an install wrote below a home: the compaction limit, idle compaction off and the "
        "hooks of the compaction gate. With no root, write into an empty home with this code and read that.",
    )
    parser.add_argument("--root", type=Path, help="The home an install wrote into; it holds .claude and .codex.")
    parser.add_argument("--target", action="append", choices=TARGETS, help="The harness to read; both when left out.")
    parser.add_argument(
        "--limit", type=int, help="The limit in thousands of tokens; the shipped default when left out."
    )
    parser.add_argument(
        "--gate",
        action="store_true",
        help="Run the installed hooks with the root as their home: a tool call is refused after a compaction until "
        "the brief. Only for a root no session works in.",
    )
    args = parser.parse_args(argv)
    if args.root is None:
        return int(not check())
    from hooks import config

    limit = config.DEFAULT_AUTO_COMPACT_AT if args.limit is None else args.limit
    failed = False
    for target in args.target or TARGETS:
        found = faults(args.root, target, limit) or (gate(args.root, target) if args.gate else [])
        failed = failed or bool(found)
        print("\n".join(found) if found else f"{target}: reads clean")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
