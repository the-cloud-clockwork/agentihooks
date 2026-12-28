from fastmcp.prompts import PromptResult

from . import compose, home


async def audit_ci(request: str = "") -> PromptResult:
    return await compose("audit_ci", await home(), request)
