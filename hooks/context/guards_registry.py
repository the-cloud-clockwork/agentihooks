"""The guards a doctrine section may name as what enforces it: the built in ones, and those its layers add."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import cast

from hooks.context import conditions, profile_chain

GUARDS = frozenset(
    {
        "approval_guard",
        "branch_guard",
        "controls_toggle",
        "credential_guard",
        "doctrine_write_guard",
        "kubectl_mutation_guard",
        "local_test_guard",
        "master_coding",
        "plan_read_guard",
        "prepush_guard",
        "prod_lockdown",
        "retry_breaker",
        "serena_binding",
        "serena_edit_guard",
        "session_cron_guard",
        "venv_guard",
        "version_guard",
    }
)
CONDITION = "conditions:"


def _condition_names(folder: Path) -> Iterable[str]:
    """Each condition of a folder by its own name and as ``conditions:<file>``."""
    parse = cast(Callable[[str], dict[str, object]], conditions.parse_filename)
    for path in folder.glob("*"):
        if path.is_file() and not conditions.is_ignored(path.name):
            with suppress(ValueError):
                yield str(parse(path.name)["name"])
                yield f"{CONDITION}{path.name}"


def _enforcement_ids(path: Path) -> Iterable[str]:
    try:
        loaded: object = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    rows = cast(dict[str, object], loaded).get("enforcements") if isinstance(loaded, dict) else loaded
    for row in cast(list[object], rows) if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(found := cast(dict[str, object], row).get("id"), str):
            yield found


def known(roots: Iterable[Path]) -> frozenset[str]:
    """GUARDS, the package's role guards and conditions, and the conditions and enforcement ids of the layers."""
    names = set(GUARDS)
    names.update(path.stem for path in (profile_chain.PACKAGE_ROLES / "_guards").glob("*.py"))
    names.update(_condition_names(profile_chain.BUILT_IN_PROFILES / "package" / "conditions"))
    for root in roots:
        names.update(_condition_names(root / ".claude" / "conditions"))
        names.update(_enforcement_ids(root / "enforcements.json"))
    return frozenset(names)
