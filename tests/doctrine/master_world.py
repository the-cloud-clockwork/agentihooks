"""The doctrine of the master with every file it names, texts made up: one marker for each section."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from hooks.doctrine.layers import Layer
from scripts.profiles import compiled

FIXTURES = Path(__file__).with_name("fixtures")
LAYERS: list[dict[str, Any]] = json.loads((FIXTURES / "master_doctrine.json").read_text())
EXPECTED: dict[str, list[str]] = json.loads((FIXTURES / "master_addresses.json").read_text())
ROLES = [("anton-base", "BASE ROLE"), ("master", "MASTER ROLE"), ("brain", ""), ("swarm-brain", "")]
NUMBERED = re.compile(r"(.+)\.(\d+(?:\.\d+)*)")


def named(index: str) -> dict[str, str]:
    """Every address the rows of an index give, with the moment its section is told."""
    found: dict[str, str] = {}
    for row in index.splitlines():
        head, address = row.rsplit(" → ", 1)
        document, title, when = head.split(" — ")
        assert document and title and address.startswith("doctrine://")
        if not address.endswith("/…"):
            found[address] = when
            continue
        for moment in when.split("; "):
            label, names = moment.split(": ")
            for name in names.split():
                assert address.replace("…", name) not in found
                found[address.replace("…", name)] = label
    return found


def body(name: str) -> str:
    return f"BODY OF {name}."


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _documents(root: Path, row: Mapping[str, Any], numbers: Mapping[str, Mapping[str, str]]) -> None:
    for name, document in row.get("documents", {}).items():
        if name in numbers:
            parts = [f"## {number} {title}\n\n{body(f'{name}/{number}')}\n" for number, title in numbers[name].items()]
            _write(root / document["path"], "\n".join([f"# {document['title']}\n", *parts]))


def _texts(root: Path, layer: str, row: Mapping[str, Any]) -> None:
    entries = {**row.get("sections", {}), **row.get("rules", {})}
    globs = row.get("globs", {})
    files: dict[Path, list[str]] = {}
    for name, entry in entries.items():
        group, _, rest = name.partition("/")
        stem, numbered, number = name.partition("#")
        if numbered:
            part = f"## {number} Part {number}\n\n" if number != "preamble" else f"# {stem.replace('-', ' ')}\n\n"
            files.setdefault(root / "manifestos" / f"{stem}.md", []).append(f"{part}{body(name)}\n")
        elif group == "shared":
            files.setdefault(root / ".claude" / "CLAUDE.md", []).append(f"## {rest}\n\n{body(name)}\n")
        elif group == "profile":
            heading = "" if rest.endswith("/preamble") else f"## {rest.partition('/')[2]}\n\n"
            files.setdefault(root / "CLAUDE.md", []).insert(0 if not heading else 9, f"{heading}{body(name)}\n")
        elif group == "skill":
            _write(
                root / "skills" / rest / "SKILL.md",
                f"---\nname: {rest}\ndescription: Does {rest}\n---\n\n{body(name)}\n",
            )
        elif group == "rule" or name.startswith("rule."):
            stem = rest or Path(entry["path"]).stem
            folder = "rules" if layer == "package" else ".claude/rules"
            front = f"---\n{yaml.safe_dump({'paths': globs[stem]})}---\n\n" if stem in globs else ""
            head = f"{front}# About {stem}\n\n{body(f'rule/{stem}')}\n"
            held = files.setdefault(root / folder / f"{stem}.md", [head])
            if heading := entry.get("heading"):
                held.append(f"## {heading}\n\n{body(name.replace('rule.', 'rule/', 1))}\n")
    for path, parts in files.items():
        _write(path, "\n".join(parts))


def write(root: Path) -> list[Layer]:
    """The layers of the master with one file for each text, a digest for each section."""
    numbers: dict[str, dict[str, str]] = {}
    for row in LAYERS:
        for name, entry in row.get("sections", {}).items():
            if (owner := entry.get("document")) and (found := NUMBERED.fullmatch(name)):
                numbers.setdefault(owner, {})[found[2]] = entry["title"]
    for name, parts in numbers.items():
        numbers[name] = dict(sorted(parts.items(), key=lambda part: [*map(int, part[0].split("."))]))
    layers: list[Layer] = []
    for row in LAYERS:
        layer = Layer(row["layer"], root / row["layer"].replace(":", "-"))
        _documents(layer.root, row, numbers)
        _texts(layer.root, layer.name, row)
        data: dict[str, Any] = {"version": 1, "documents": row.get("documents", {})}
        for kind in ("sections", "rules"):
            data[kind] = {name: {**entry, "digest": f"Digest of {name}."} for name, entry in row.get(kind, {}).items()}
        data["kernel"] = {name: {"text": f"Digest of {name}."} for name in row.get("kernel", [])}
        _write(layer.root / "doctrine.yaml", yaml.safe_dump(data, sort_keys=False))
        layers.append(layer)
    return layers


def rule_files(layers: Sequence[Layer]) -> dict[str, Path]:
    return {
        path.name: path
        for layer in layers
        for folder in (layer.root / "rules", layer.root / ".claude" / "rules")
        for path in sorted(folder.glob("*.md"))
    }


def origins(layers: Sequence[Layer], excluded: Sequence[str] = ()) -> list[compiled.Origin]:
    return compiled.origins(layers, rule_files(layers), excluded)
