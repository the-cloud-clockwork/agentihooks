from fastmcp.prompts import PromptResult

from . import compose, home


async def init_swarm(request: str = "") -> PromptResult:
    return await compose("init_swarm", await home(), request)
