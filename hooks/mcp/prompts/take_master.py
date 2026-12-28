from fastmcp.prompts import PromptResult

from . import compose, home


async def take_master(request: str = "") -> PromptResult:
    return await compose("take_master", await home(), request)
