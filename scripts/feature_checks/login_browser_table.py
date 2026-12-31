"""Live check that the loaded bundle names no browser for any login, so the login clock starts none of them."""

import json
import os
from pathlib import Path
from typing import Any, cast


def empty() -> bool:
    """Whether the bundle has its table of login browsers and the table holds no row."""
    from hooks.context import profile_chain

    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    tables = list(bundle.glob("profiles/*/login-browsers.json")) if bundle else []
    return bool(tables) and all(json.loads(table.read_text(encoding="utf-8")) == {} for table in tables)
