from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scripts.mcp_serving.templates import TemplatesProvider as TemplatesProvider

__all__ = ["TemplatesProvider", "register"]


def register(mcp: Any, categories: Sequence[str]) -> None:
    if "disclosure" not in categories:
        return
    from scripts.mcp_serving.templates import register as serve

    serve(mcp, categories)


def __getattr__(name: str) -> Any:
    if name == "TemplatesProvider":
        from scripts.mcp_serving.templates import TemplatesProvider

        return TemplatesProvider
    raise AttributeError(name)
