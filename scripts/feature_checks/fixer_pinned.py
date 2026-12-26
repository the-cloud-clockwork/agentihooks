"""Fresh session check that a green dev run closes a promotion fixer only when a test pins the failure."""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import MagicMock

from scripts.swarm import fixer_pin, promotion_watch

RED = "a" * 40
FIX = "b" * 40


def closed(names: str) -> bool:
    """Whether a green run closes a fixer whose commit changed the file ``names``."""
    task = {
        "id": "promo-1-0",
        "title": "Promotion red: helm",
        "state": "open",
        "contract": dict(fixer_pin.CONTRACT),
        "description": f"The dev gate run 1 of Tests failed in the job helm at commit {RED}: https://example.com.",
    }

    def read(url: str, jq: str, pages: tuple[str, ...]) -> list[dict[str, Any]]:
        if f"/commits/{FIX}" in url:
            return [{"filename": names, "patch": ""}]
        return [{"sha": FIX, "message": "Repair it; task promo-1-0"}, {"sha": RED, "message": "The red one"}]

    def finish(_slug: str, texts: dict[str, str], *_rest: Any) -> set[str]:
        return set(texts)

    ledger = cast(Any, MagicMock())
    ledger.finish_tasks.side_effect = finish
    pins = fixer_pin.Pins(FIX, "https://example.com", read)
    last = {"id": 2, "html_url": "https://example.com/2"}
    found: Any = cast(Any, promotion_watch)._green("probe", ledger, {"tasks": [task]}, last, pins, set[str](), 1)
    return bool(found.tried)


def by_a_test_only() -> bool:
    """Whether the run closes the fixer whose commit changed a test and leaves the one that changed only code open."""
    return closed("tests/test_helm.py") and not closed("scripts/helm.py")
