from fastmcp.prompts import PromptResult

from . import compose, home


async def handoff(request: str = "") -> PromptResult:
    return await compose("handoff", await home(), request)
