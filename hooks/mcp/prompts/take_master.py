from __future__ import annotations

from typing import TYPE_CHECKING

from . import compose, home

if TYPE_CHECKING:
    from fastmcp.prompts import PromptResult


async def take_master(request: str = "") -> PromptResult:
    return await compose("take_master", await home(), request)
