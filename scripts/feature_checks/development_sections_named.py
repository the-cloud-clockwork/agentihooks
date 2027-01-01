"""Live check that the linked bundle names every numbered section of the Development manifesto this session's home loads
by a digest or a trigger, read from the home's own record and the bundle's doctrine file."""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

MANIFESTO, DOCUMENT = "DEVELOPMENT-MANIFESTO", "dev."


def _declared(bundle: Path, manifesto: str, document: str) -> set[str]:
    """The sections of the manifesto the bundle's doctrine file gives a digest or a trigger, as the home numbers them."""
    import yaml

    from scripts.profiles import sidecar

    file = bundle / sidecar.NAME
    found: dict[str, Any] = (yaml.safe_load(file.read_text()) if file.is_file() else None) or {}
    rows = cast(dict[str, dict[str, Any]], found.get("sections") or {})
    named = [key for key, row in rows.items() if row.get("digest") or row.get("triggers")]
    return {f"{manifesto}#{key.removeprefix(document)}" for key in named if key.startswith(document)}


def named(environ: Mapping[str, str] = os.environ, manifesto: str = MANIFESTO, document: str = DOCUMENT) -> bool:
    """Whether the home loads numbered sections of the manifesto and each is declared by the bundle and has a trigger
    or a digest within the budget."""
    from hooks.context import profile_chain
    from scripts.profiles import doctrine, doctrine_check

    home = doctrine.session_home(environ)
    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), environ))
    if home is None or bundle is None:
        return False
    found = doctrine.record(home)
    rows = [row["id"] for row in cast(list[dict[str, str]], found["docs"]) if row["group"] == manifesto]
    loaded = {row for row in rows if row != f"{manifesto}#preamble"}
    sidecar = cast(dict[str, Any], found.get("sidecar") or {})
    sections = cast(dict[str, dict[str, Any]], sidecar.get("sections") or {})

    def told(section: str) -> bool:
        row = sections.get(section, {})
        return bool(row.get("triggers")) or 0 < len(row.get("digest", "")) <= doctrine_check.BUDGETS["digest"]

    return (
        bool(loaded) and loaded <= _declared(bundle, manifesto, document) and all(told(section) for section in loaded)
    )
