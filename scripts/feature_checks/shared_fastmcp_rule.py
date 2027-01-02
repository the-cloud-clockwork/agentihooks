import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import yaml

from hooks.doctrine import layers, loader
from scripts.doctrine import compile as compiler
from scripts.instruction_register import operator_rules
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


def _hold(name: str, home: compiler.Compiled, lapsed: operator_rules.Lapsed, chain: list[tuple[str, Path]]) -> None:
    """Raise ValueError when the finished start, or the Codex one of a master, is above the renderer's limit."""
    from scripts.profiles import render

    start = render.finished(name, start_text(home, (render.HEADER, render.FOOTER)), lapsed, switched=True)
    for push in (False, True) if cast(Any, render)._is_master(chain) else ():
        render.codex_master_start(start, push, switched=True)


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
            home = compiler.compile(doctrine, chain, harness, every_role=source is None)
            for name, _ in chain:
                _hold(name, home, operator_rules.Lapsed(), chain)
            yield home


def _profile_homes() -> Iterator[compiler.Compiled]:
    """The start of the default profile and of each profile of the linked bundle whose own file says disclosure on.
    A finished start above the renderer's limit raises ValueError."""
    from scripts.profiles import render

    private = cast(Any, render)
    bundle = cast(Path | None, private._bundle())
    lapsed = operator_rules.lapsed(bundle)
    cards = [private._install_module().PROFILES_DIR / "default" / "profile.yml"]
    cards += sorted((bundle / "profiles").glob("*/profile.yml")) if bundle else []
    for card in cards:
        if switch(cast(dict[str, object], yaml.safe_load(card.read_text()) or {}).get(KEY)):
            chain = private._chain(card.parent.name)
            home = build(private._origins(bundle, chain), chain)
            _hold(card.parent.name, home, lapsed, chain)
            yield home


def holds() -> bool:
    if not any((PACKAGE / "roles").glob("*/CLAUDE.md")):
        return False
    try:
        return all(_once(home) for home in (*_package_homes(), *_profile_homes()))
    except (ValueError, OSError):
        return False
