from __future__ import annotations

from typing import TYPE_CHECKING

from . import compose, home

if TYPE_CHECKING:
    from fastmcp.prompts import PromptResult


async def release_dance(request: str = "") -> PromptResult:
    return await compose("release_dance", await home(), request)
