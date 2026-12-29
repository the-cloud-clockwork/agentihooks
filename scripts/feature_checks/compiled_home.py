"""Live check that the switch of a profile gives its homes compiled doctrine: a short start text, path rules as rule
files and the trigger rows as a file, played by new processes that render a made up profile into scratch homes."""

import json
import os
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
PROFILE = "switched"
RULE = "python-files"
WORDS = "Every made up Python file is typed."
GLOBS = "**/*.py"
START_LIMIT = 16_000
KERNEL = "Synthetic compiler kernel."
ROLE = "Synthetic compiler role."
BODY = "Synthetic manifesto body."
INDEX = "probe.3 — Trigger proof — bash.python → doctrine://probe.3"


def rendered(place: Path, on: bool) -> Path:
    """The root of the homes a new process renders with the profile's value *on* against the opposite environment."""
    bundle, out = place / "bundle", place / "out"
    files = {
        f"profiles/{PROFILE}/profile.yml": f"name: {PROFILE}\ndisclosure: {'on' if on else 'off'}\n",
        f"profiles/{PROFILE}/CLAUDE.md": "A made up profile.\n",
        "manifestos/PROBE-MANIFESTO.md": f"# Probe Manifesto\n\n## 2. Role proof\n\n{BODY}\n\n## 3. Trigger proof\n\nBODY\n",
        "doctrine.yaml": (
            "version: 1\nkernel:\n"
            f"  probe: {{text: {KERNEL}}}\n"
            "sections:\n"
            f"  probe.2: {{title: Role proof, level: role, digest: {ROLE}}}\n"
            "  probe.3: {title: Trigger proof, level: trigger, digest: Read before Python., "
            "triggers: {tools: [bash.python]}}\n"
        ),
        f".claude/rules/{RULE}.md": f'---\npaths:\n  - "{GLOBS}"\n---\n\n{WORDS}\n',
    }
    for name, text in files.items():
        (bundle / name).parent.mkdir(parents=True, exist_ok=True)
        (bundle / name).write_text(text)
    env = {"HOME": str(place), "PATH": os.environ.get("PATH", os.defpath)}
    render = [sys.executable, "-m", "scripts.profiles.render", "render", PROFILE, "--target", "codex"]
    subprocess.run(
        [*render, "--out", str(out), "--bundle", str(bundle)],
        cwd=ROOT,
        env={**env, "AGENTIHOOKS_DISCLOSURE": "off" if on else "on"},
        capture_output=True,
        timeout=SECONDS,
        check=True,
    )
    return next((out / "profiles" / ".homes" / PROFILE).glob("*/claude/CLAUDE.md")).parents[1]


def compiled(root: Path) -> bool:
    """Whether the homes under *root* start with compiled doctrine and keep the path rule out of the start text."""
    from scripts.profiles.doctrine import path_rule, rule_paths

    claude = root / "claude"
    start, folder, table = (claude / "CLAUDE.md").read_text(), claude / "rules", claude / ".agentihooks-triggers.json"
    if not folder.is_dir() or not table.is_file():
        return False
    rules = {path.name: path.read_text() for path in folder.iterdir()}
    packaged = {
        path.name: rule_paths(path.read_text())
        for path in (ROOT / "profiles" / "package" / "rules").glob("*.md")
        if path_rule(path.read_text())
    }
    limited = "project_doc_max_bytes" in tomllib.loads((root / "codex" / "config.toml").read_text())
    named = {row["source"] for row in json.loads((root / "claude.sources.json").read_text())}
    return (
        len(start) <= START_LIMIT
        and all(part in start for part in (KERNEL, ROLE, INDEX))
        and "<!-- manifesto:" not in start
        and BODY not in start
        and WORDS not in start
        and f"{RULE}.md" in rules
        and all(
            name in packaged and rule_paths(text) == packaged[name]
            for name, text in rules.items()
            if name != f"{RULE}.md"
        )
        and all(words in rules[f"{RULE}.md"] for words in ("paths:", GLOBS, WORDS))
        and json.loads(table.read_text())[f"rule/{RULE}"]["paths"] == [GLOBS]
        and f"doctrine://rule/{RULE}" in named
        and not limited
    )


def inline(root: Path) -> bool:
    """Whether the homes under *root* load the path rule in the start text and hold no compiled file."""
    claude = root / "claude"
    held = [name for name in ("rules", ".agentihooks-triggers.json") if (claude / name).exists()]
    return not held and WORDS in (claude / "CLAUDE.md").read_text()


def by_switch() -> bool:
    """Whether a profile's own on compiles its homes and its own off leaves them inline, whatever the environment."""
    with TemporaryDirectory() as folder, ThreadPoolExecutor(2) as pool:
        on, off = pool.map(rendered, (Path(folder) / "on", Path(folder) / "off"), (True, False))
        return compiled(on) and inline(off)
