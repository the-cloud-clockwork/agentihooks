import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import yaml

from hooks.doctrine import layers, loader
from hooks.doctrine.schema import DoctrineError
from scripts.doctrine import compile as compiler
from scripts.profiles.compiled import build, start_text
from scripts.profiles.doctrine import KEY, switch

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
HEADING = "# FastMCP — Four Components, One Way (HARD RULE)"
REMOVED = re.compile(
    r"(?<![A-Za-z0-9])(?:doctrine_(?:read|lookup|index|brief)|resource_(?:list|read)|prompt[_]get)(?![A-Za-z0-9_])"
    r"|\bagentihooks\s+doctrine\s+(?:read|index|lookup)\b"
)


def _once(compiled: compiler.Compiled) -> bool:
    text = start_text(compiled, ("", ""))
    return text.splitlines().count(HEADING) == 1 and not REMOVED.search(text)


def _package_homes() -> Iterator[compiler.Compiled]:
    for source in [None, *sorted((PACKAGE / "roles").glob("*/CLAUDE.md"))]:
        roots = [layers.Layer("package", PACKAGE)]
        chain = []
        if source is not None:
            name = source.parent.name
            roots.append(layers.Layer(f"package:{name}", source.parent))
            chain = [(name, source)]
        doctrine = loader.load(roots)
        for harness in ("claude", "codex"):
            yield compiler.compile(doctrine, chain, harness, every_role=source is None)


def _profile_homes() -> Iterator[compiler.Compiled]:
    """The start of the default profile and of each profile of the linked bundle whose own file says disclosure on."""
    from scripts import install
    from scripts.profiles import render

    private = cast(Any, render)
    bundle = cast(Path | None, private._bundle())
    cards = [install.PROFILES_DIR / "default" / "profile.yml"]
    cards += sorted((bundle / "profiles").glob("*/profile.yml")) if bundle else []
    for card in cards:
        if switch(cast(dict[str, object], yaml.safe_load(card.read_text()) or {}).get(KEY)):
            chain = private._chain(card.parent.name)
            yield build(private._origins(bundle, chain), chain)


def holds() -> bool:
    if not any((PACKAGE / "roles").glob("*/CLAUDE.md")):
        return False
    try:
        return all(_once(home) for home in (*_package_homes(), *_profile_homes()))
    except (DoctrineError, OSError):
        return False
