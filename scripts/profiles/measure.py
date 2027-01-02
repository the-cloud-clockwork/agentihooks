from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple, cast

from scripts import select_profile

PROMPT = "Reply with the single word OK."
LAYERS = ("plugins", "mcp", "persona", "hooks")
PERSONA = ("CLAUDE.md", "rules")
COPIED = ("settings.json", ".claude.json")
STRIPPED = ("CLAUDE_CONFIG_DIR", "AGENTIHOOKS_AGENT_NAME")
CLAUDE_ARGS = ["-p", PROMPT, "--output-format", "stream-json", "--verbose", "--max-turns", "1"]
CODEX_ARGS = ["exec", "--json", "--skip-git-repo-check", PROMPT]
CLAUDE_USAGE = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
TIMEOUT_S = 600


class MeasureError(RuntimeError):
    pass


class Reading(NamedTuple):
    tokens: int
    pending: tuple[str, ...]


def _environment(environ: Mapping[str, str]) -> dict[str, str]:
    return {k: v for k, v in environ.items() if k not in STRIPPED and not k.startswith("AGENTIHOOKS_SWARM")}


def _claude_home(rendered: Path, dst: Path, off: frozenset[str]) -> Path:
    for item in rendered.iterdir():
        if item.name not in COPIED and not ("persona" in off and item.name in PERSONA):
            (dst / item.name).symlink_to(item)
    settings = json.loads((rendered / "settings.json").read_text())
    if "plugins" in off:
        settings["enabledPlugins"] = dict.fromkeys(settings.get("enabledPlugins") or {}, False)
    if "hooks" in off:
        settings.pop("hooks", None)
    (dst / "settings.json").write_text(json.dumps(settings))
    claude_json = json.loads((rendered / ".claude.json").read_text())
    if "mcp" in off:
        claude_json["mcpServers"] = {}
    (dst / ".claude.json").write_text(json.dumps(claude_json))
    return dst


def _codex_home(rendered: Path, dst: Path, off: frozenset[str]) -> Path:
    import tomlkit

    for item in rendered.iterdir():
        if item.name != "config.toml" and not ("persona" in off and item.name == "AGENTS.md"):
            (dst / item.name).symlink_to(item)
    config = tomllib.loads((rendered / "config.toml").read_text())
    for layer in ("plugins", "hooks"):
        if layer in off:
            config.setdefault("features", {})[layer] = False
    if "mcp" in off:
        config.pop("mcp_servers", None)
    state = config.get("hooks", {}).get("state")
    if state:
        # Codex keys hook trust by the hooks file path, so the copy's own path must carry it.
        config["hooks"]["state"] = {f"{dst}{k.removeprefix(str(rendered))}": v for k, v in state.items()}
    (dst / "config.toml").write_text(tomlkit.dumps(config))
    return dst


def first_turn(agent: str, stdout: str) -> Reading | None:
    pending: tuple[str, ...] = ()
    for line in stdout.splitlines():
        try:
            event: Any = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if cast(dict[str, Any], event).get("subtype") == "init":
            pending = tuple(
                s["name"] for s in cast(dict[str, Any], event).get("mcp_servers", []) if s.get("status") != "connected"
            )
        if agent == "claude" and cast(dict[str, Any], event).get("type") == "assistant":
            usage = cast(dict[str, Any], event)["message"]["usage"]
            return Reading(sum(usage.get(key, 0) for key in CLAUDE_USAGE), pending)
        if agent == "codex" and cast(dict[str, Any], event).get("type") == "turn.completed":
            return Reading(event["usage"]["input_tokens"], pending)
    return None


def measure(
    name: str,
    agent: str,
    off: frozenset[str],
    environ: Mapping[str, str] | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Reading:
    base = _environment(os.environ if environ is None else environ)
    native = CLAUDE_ARGS if agent == "claude" else CODEX_ARGS
    env, flags = select_profile.prepare(name, agent, "", "", native, base)
    with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as work:
        if agent == "claude":
            env["CLAUDE_CONFIG_DIR"] = str(_claude_home(Path(env["CLAUDE_CONFIG_DIR"]), Path(home), off))
        else:
            env["CODEX_HOME"] = str(_codex_home(Path(env["CODEX_HOME"]), Path(home), off))
        result = run(
            ["agentihooks", agent, *flags],
            cwd=work,
            env={**base, **env},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
        )
    reading = first_turn(agent, result.stdout)
    if reading is None:
        raise MeasureError(f"no usage in session output: {result.stderr.strip()[-500:]}")
    return reading


def _row(layer: str, reading: Reading, cost: str) -> str:
    return f"{layer:<8}{reading.tokens:>7}{cost:>6}  {','.join(reading.pending)}".rstrip()


def _breakdown(name: str, agent: str) -> list[str]:
    full = measure(name, agent, frozenset())
    lines = [
        f"{name} ({agent}) first turn input tokens",
        f"{'layer':<8}{'tokens':>7}{'cost':>6}  mcp not connected",
        _row("full", full, ""),
    ]
    for layer in LAYERS:
        reading = measure(name, agent, frozenset({layer}))
        lines.append(_row(layer, reading, str(full.tokens - reading.tokens)))
    return lines


LABELS = {
    "start": "start floors",
    "role": "role",
    "path": "path rules",
    "index": "index",
    "trigger": "trigger index",
}


PERSONAS = {"claude": "CLAUDE.md", "codex": "AGENTS.md", "copilot": "copilot-instructions.md"}


class Size(NamedTuple):
    bytes: int = 0
    characters: int = 0
    lines: int = 0

    def plus(self, other: Size) -> Size:
        return Size(*(mine + more for mine, more in zip(self, other)))

    def less(self, other: Size) -> Size:
        return Size(*(mine - more for mine, more in zip(self, other)))


def _size(body: bytes) -> Size:
    return Size(len(body), len(body.decode()), len(body.splitlines()))


def _load_row(label: str, size: Size) -> str:
    return f"{label:<14}{size.bytes:>8} bytes {size.characters:>8} characters {size.lines:>6} lines"


def render_scratch(
    name: str, agent: str, scratch: Path, environ: Mapping[str, str] | None = None, *, bundle: Path | None = None
) -> Path:
    if not name or name in {".", ".."} or Path(name).name != name:
        raise MeasureError(f"invalid profile name: {name!r}")
    home = scratch / "profiles" / name / agent
    if not home.resolve().is_relative_to(scratch.resolve()):
        raise MeasureError("profile home escapes the scratch directory")
    argv = [
        sys.executable,
        "-m",
        "scripts.profiles.render",
        "render",
        name,
        "--target",
        agent,
        "--out",
        str(scratch),
        *(["--bundle", str(bundle)] if bundle else []),
    ]
    env = {**os.environ, **(environ or {})}
    result = subprocess.run(argv, cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, env=env)
    if result.returncode:
        raise MeasureError(f"render failed: {result.stderr.strip()[-500:]}")
    return home


def _inline_load(persona: bytes) -> list[str]:
    from scripts.profiles import doctrine

    classes = ("shared", "profiles", "rules", "path rules", "manifestos", "other", "index")
    parts = {label: bytearray() for label in classes}
    sections = re.split(
        rb"(?m)(?=^<!-- (?:(?:(?:shared |user )?bundle shared directives|ci-manifesto) -->|profile: |rule: )"
        rb"|^Profile binding canary: )",
        persona,
    )
    for section in sections:
        marker, _, body = section.partition(b"\n")
        if marker.endswith(b" shared directives -->"):
            label = "shared"
        elif marker.startswith(b"<!-- profile: "):
            label = "profiles"
        elif marker.startswith(b"<!-- rule: "):
            label = "path rules" if doctrine.path_rule(body.decode()) else "rules"
        elif marker == b"<!-- ci-manifesto -->":
            label = "manifestos"
        else:
            label = "other"
        parts[label].extend(section)
    return [_load_row(f"  {label}", _size(bytes(body))) for label, body in parts.items()]


def _persona(home: Path) -> bytes:
    path = next((home / name for name in PERSONAS.values() if (home / name).is_file()), None)
    if path is None:
        raise MeasureError(f"{home} holds no rendered persona")
    return path.read_bytes()


def static(home: Path) -> list[str]:
    from scripts.profiles import doctrine, named_skills

    persona = _persona(home)
    whole = _size(persona)
    lines = [_load_row("persona", whole)]
    held, documents = Size(), 0
    if (home / doctrine.DIR / doctrine.INDEX).is_file():
        found = doctrine.record(home)
        load = cast(dict[str, list[int]], found["load"])
        parts = [*doctrine.CLASSES, *([doctrine.TRIGGER] if doctrine.TRIGGER in load else [])]
        sizes = {part: Size(load[part][0], load[part][2], load[part][1]) for part in parts}
        lines += [_load_row(f"  {LABELS[part]}", size) for part, size in sizes.items()]
        other = whole
        for size in sizes.values():
            other = other.less(size)
        lines.append(_load_row("  other", other))
        demand = [row for row in cast(list[dict[str, str]], found["docs"]) if row["place"] == "demand"]
        documents = len(demand)
        for row in demand:
            held = held.plus(_size((home / row["file"]).read_bytes()))
    else:
        lines.append("  inline: no disclosure key")
        lines.extend(_inline_load(persona))
    lines.append(f"{_load_row('on demand', held)} {documents} docs")
    skills = sorted((home / "skills").glob("*/SKILL.md"))
    named = named_skills.named(home)
    names = {path: path.parent.name for path in skills}
    described = "".join(name if name in named else doctrine.describe(path.read_text()) for path, name in names.items())
    listed = Size(len(described.encode()), len(described), len(skills))
    lines.append(f"{_load_row('skills listed', listed)} {len(skills)} skills")
    return lines


def static_load(name: str, agent: str) -> list[str]:
    with tempfile.TemporaryDirectory() as scratch:
        return [f"{name} ({agent}) static start load", *static(render_scratch(name, agent, Path(scratch)))]


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name")
    parser.add_argument("--agent", choices=tuple(PERSONAS), default="claude")
    parser.add_argument("--without", action="append", choices=LAYERS, default=[])
    parser.add_argument("--breakdown", action="store_true")
    parser.add_argument(
        "--chars", action="store_true", help="Count rendered characters and bytes without starting a harness"
    )
    parser.add_argument("--static", action="store_true", help="Measure the rendered files without starting a harness")


def main(args: argparse.Namespace) -> int:
    if args.agent == "copilot" and not (args.static or args.chars):
        print("ERROR: copilot has only a static measure; add --static", file=sys.stderr)
        raise SystemExit(2)
    try:
        if args.chars:
            if args.without:
                raise MeasureError("--chars cannot be combined with --without")
            lines = static_load(args.name, args.agent)
        elif args.static:
            if args.breakdown or args.without:
                raise MeasureError("--static cannot be combined with --breakdown or --without")
            lines = static_load(args.name, args.agent)
        elif args.breakdown:
            lines = _breakdown(args.name, args.agent)
        else:
            reading = measure(args.name, args.agent, frozenset(args.without))
            without = f" without {','.join(args.without)}" if args.without else ""
            pending = f", mcp not connected: {','.join(reading.pending)}" if reading.pending else ""
            lines = [f"{args.name} ({args.agent}){without}: {reading.tokens} first turn input tokens{pending}"]
    except (MeasureError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0
