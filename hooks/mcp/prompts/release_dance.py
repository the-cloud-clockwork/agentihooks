from fastmcp.prompts import PromptResult

from . import compose, home


async def release_dance(request: str = "") -> PromptResult:
    return await compose("release_dance", await home(), request)
