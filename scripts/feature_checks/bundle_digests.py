"""Live check that the profile home of this session holds a digest for every doctrine section it loads from the linked
bundle, read from the home's own record and the source rows written beside it."""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast


def _group(source: Path) -> str:
    """The doctrine group a bundle file fills, by its path inside the bundle."""
    folder = source.parent.name
    if folder == "manifestos":
        return source.stem
    if folder == "rules":
        return f"rule/{source.stem}"
    return "shared" if folder == ".claude" else f"profile/{folder}"


def _owned(home: Path, bundle: Path) -> set[str]:
    """The doctrine groups of this home that come from the bundle."""
    from scripts.profiles import sources

    rows = json.loads(sources.path(home.parent.name, home.name, home.parent.parent).read_text())
    files = [Path(row["locator"]["repo"], row["locator"]["path"]) for row in cast(list[dict[str, Any]], rows)]
    return {_group(file.relative_to(bundle)) for file in files if file.is_relative_to(bundle)}


def digested(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether each bundle section of this session's home has a digest within the budget and its doctrine check finds
    no fault."""
    from hooks.context import profile_chain
    from scripts.profiles import doctrine, doctrine_check

    home = doctrine.session_home(environ)
    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    if home is None or bundle is None:
        return False
    found = doctrine.record(home)
    groups = _owned(home.resolve(), bundle.resolve())
    owned = [row["id"] for row in cast(list[dict[str, str]], found["docs"]) if row["group"] in groups]
    sidecar = cast(dict[str, Any], found.get("sidecar") or {})
    sections = cast(dict[str, dict[str, str]], sidecar.get("sections") or {})
    sizes = [len(sections.get(key, {}).get("digest", "")) for key in owned]
    fits = all(0 < size <= doctrine_check.BUDGETS["digest"] for size in sizes)
    return bool(sizes) and fits and not doctrine_check.faults(home)
