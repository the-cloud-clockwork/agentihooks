from __future__ import annotations

from typing import TYPE_CHECKING

from . import compose, home

if TYPE_CHECKING:
    from fastmcp.prompts import PromptResult


async def init_swarm(request: str = "") -> PromptResult:
    return await compose("init_swarm", await home(), request)
