"""The question a tool puts to the user before it does what only they decide, and the refusal where nobody can answer.

An older client is asked in the middle of the call. Revision 2026-07-28 has no way back to the client: the tool returns
the question, and the client calls it again with the answer.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
from collections.abc import Awaitable, Callable, Set
from typing import TYPE_CHECKING, Any, ParamSpec

if TYPE_CHECKING:
    from fastmcp import Context
    from mcp.types import InputRequiredResult

P = ParamSpec("P")
ANSWER = "confirm"
REFUSED = "needs the operator; refused"
NOT_AGREED = "the user did not agree; nothing was done"


class Unanswered(Exception):
    """The question the tool returns, for the client to call it again with the answer."""

    def __init__(self, question: InputRequiredResult) -> None:
        super().__init__(ANSWER)
        self.question = question


async def confirm(ctx: Context, message: str) -> bool:
    """Whether the user agrees; ToolError where nobody can be asked, Unanswered while the client still has to ask."""
    from fastmcp.exceptions import ToolError
    from fastmcp.server.elicitation import AcceptedElicitation
    from mcp.shared.exceptions import MCPError
    from mcp_types.version import MODERN_PROTOCOL_VERSIONS

    request = ctx.request_context
    try:
        if request is not None and request.protocol_version in MODERN_PROTOCOL_VERSIONS:
            return _answered(ctx, message)
        answer = await ctx.elicit(message, response_type=bool)
    except MCPError as error:
        raise ToolError(REFUSED) from error
    except ValueError:
        return False
    return isinstance(answer, AcceptedElicitation) and answer.data is True


def _answered(ctx: Context, message: str) -> bool:
    """The answer the second call carries to this very question; ValueError when a yes comes without one."""
    from fastmcp.exceptions import ToolError
    from fastmcp.server.elicitation import handle_elicit_accept, parse_elicit_response_type
    from mcp.types import ClientCapabilities, ElicitationCapability, ElicitResult

    given = (ctx.input_responses or {}).get(ANSWER)
    if given is not None and ctx.request_state == message:
        if not isinstance(given, ElicitResult) or given.action != "accept":
            return False
        return handle_elicit_accept(parse_elicit_response_type(bool), given.content).data is True
    if not ctx.session.check_client_capability(ClientCapabilities(elicitation=ElicitationCapability())):
        raise ToolError(REFUSED)
    raise Unanswered(_question(message))


def _question(message: str) -> InputRequiredResult:
    from fastmcp.server.elicitation import parse_elicit_response_type
    from mcp.types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult

    form = ElicitRequestFormParams(message=message, requested_schema=parse_elicit_response_type(bool).schema)
    return InputRequiredResult(input_requests={ANSWER: ElicitRequest(params=form)}, request_state=message)


def _refusal(reason: str) -> str:
    return json.dumps({"success": False, "error": reason})


def asking_tool(
    mcp: Any, question: Callable[P, str], *, tags: Set[str] = frozenset()
) -> Callable[[Callable[P, str]], Callable[P, str]]:
    """Register a function that blocks as a tool that asks first; question answers "" for a call that needs no yes."""

    def register(function: Callable[P, str]) -> Callable[P, str]:
        mcp.tool(output_schema=None, tags=set(tags) or None)(_asking(function, question))
        return function

    return register


def _asking(function: Callable[P, str | Awaitable[str]], question: Callable[P, str]) -> Callable[P, Awaitable[Any]]:
    @functools.wraps(function)
    async def run(*args: P.args, **kwargs: P.kwargs) -> Any:
        from fastmcp.exceptions import ToolError
        from fastmcp.server.dependencies import get_context

        try:
            message = await asyncio.to_thread(question, *args, **kwargs)
        except ValueError as fault:
            return _refusal(str(fault))
        if message:
            try:
                agreed = await confirm(get_context(), message)
            except Unanswered as waiting:
                return waiting.question
            except ToolError as refused:
                return _refusal(str(refused))
            if not agreed:
                return _refusal(NOT_AGREED)
        if inspect.iscoroutinefunction(function):
            return await function(*args, **kwargs)
        return await asyncio.to_thread(function, *args, **kwargs)

    return run
