from __future__ import annotations

from typing import TYPE_CHECKING

from . import compose, home

if TYPE_CHECKING:
    from fastmcp.prompts import PromptResult


async def handoff(request: str = "") -> PromptResult:
    return await compose("handoff", await home(), request)
