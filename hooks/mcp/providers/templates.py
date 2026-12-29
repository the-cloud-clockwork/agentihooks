from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def register(mcp: Any, categories: Sequence[str]) -> None:
    if "disclosure" not in categories:
        return
    from scripts.mcp_serving.templates import register as serve

    serve(mcp, categories)
