"""Where the brief of a doctrine search gets its words: nowhere by default, a model gateway, or the caller's own model.

The key of the gateway is read at the call from the variable the settings name, and never leaves this module.
"""

from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_context
from mcp.types import (
    ClientCapabilities,
    CreateMessageRequest,
    CreateMessageRequestParams,
    CreateMessageResult,
    InputRequiredResult,
    SamplingCapability,
    SamplingMessage,
    TextContent,
)
from mcp.types.version import MODERN_PROTOCOL_VERSIONS

PREFIX = "AGENTIHOOKS_DOCTRINE_SAMPLER"
GATEWAY = "gateway"
BORROW = "borrow_caller_model"
NAMED = ("URL", "MODEL", "KEY_VARIABLE")
TOKENS = 200
SECONDS = 30
INPUT_KEY = "doctrine_sampling"
REFUSED = "this client lends no model: read the documents doctrine_lookup names instead"
UNREACHED = "the model gateway gave no usable answer: read the documents doctrine_lookup names instead"


class Sampler(Protocol):
    async def complete(self, system: str, prompt: str, max_tokens: int) -> str: ...


@dataclass(frozen=True)
class NoSampler:
    async def complete(self, system: str, prompt: str, max_tokens: int) -> str:
        raise ToolError(f"no model is configured: set {PREFIX}")

    async def sample(self, system: str, text: str) -> str:
        return await self.complete(system, text, TOKENS)


@dataclass(frozen=True)
class GatewaySampler:
    url: str
    model: str
    key_variable: str

    async def complete(self, system: str, prompt: str, max_tokens: int) -> str:
        from scripts.instruction_register.gateway import access_headers, checked_gateway_url

        try:
            import httpx
            from anthropic import AsyncAnthropic

            url = checked_gateway_url(self.url).rstrip("/")
            async with (
                httpx.AsyncClient(follow_redirects=False) as transport,
                AsyncAnthropic(
                    base_url=url,
                    api_key=os.environ[self.key_variable],
                    default_headers=access_headers(url),
                    http_client=transport,
                    timeout=SECONDS,
                    max_retries=0,
                ) as client,
            ):
                answer = await client.messages.create(
                    model=self.model,
                    system=system,
                    max_tokens=max_tokens,
                    temperature=0,
                    messages=[{"role": "user", "content": prompt}],
                )
                text = "".join(block.text for block in answer.content if block.type == "text")
                if not text:
                    raise ToolError(UNREACHED)
                return text
        except Exception:
            raise ToolError(UNREACHED) from None

    async def sample(self, system: str, text: str) -> str:
        return await self.complete(system, text, TOKENS)


class SamplingInputRequired(Exception):
    def __init__(self, result: InputRequiredResult) -> None:
        super().__init__("caller sampling input required")
        self.result = result


async def borrow_caller_model(prompt: str, system: str = "", max_tokens: int = TOKENS) -> str | InputRequiredResult:
    ctx = get_context()
    session = ctx.session
    if not session.check_client_capability(ClientCapabilities(sampling=SamplingCapability())):
        raise ToolError(REFUSED)
    request = CreateMessageRequest(
        params=CreateMessageRequestParams(
            messages=[SamplingMessage(role="user", content=TextContent(type="text", text=prompt))],
            max_tokens=max_tokens,
            system_prompt=system,
        )
    )
    context = ctx.request_context
    if context is not None and context.protocol_version in MODERN_PROTOCOL_VERSIONS:
        state = hashlib.sha256(request.model_dump_json(by_alias=True).encode()).hexdigest()
        if ctx.input_responses is not None:
            answer = ctx.input_responses.get(INPUT_KEY)
            if (
                ctx.request_state != state
                or not isinstance(answer, CreateMessageResult)
                or not isinstance(answer.content, TextContent)
            ):
                raise ToolError(REFUSED)
            return answer.content.text
        return InputRequiredResult(input_requests={INPUT_KEY: request}, request_state=state)
    if not session.can_send_request:
        raise ToolError(REFUSED)
    answer = await session.send_request(request, CreateMessageResult)
    if not isinstance(answer.content, TextContent):
        raise ToolError(REFUSED)
    return answer.content.text


@dataclass(frozen=True)
class CallerSampler:
    async def complete(self, system: str, prompt: str, max_tokens: int) -> str:
        result = await borrow_caller_model(prompt, system, max_tokens)
        if isinstance(result, InputRequiredResult):
            raise SamplingInputRequired(result)
        return result

    async def sample(self, system: str, text: str) -> str:
        return await self.complete(system, text, TOKENS)


def configured(environ: Mapping[str, str]) -> Sampler:
    kind = environ.get(PREFIX, "").strip().lower()
    if kind == BORROW:
        return CallerSampler()
    keys = ("BASE_URL", "MODEL", "API_KEY_ENV")
    values = tuple(environ.get(f"AGENTIHOOKS_SAMPLING_{name}", "").strip() for name in keys)
    modern = any(values)
    url, model, key_variable = values if modern else (environ.get(f"{PREFIX}_{name}", "").strip() for name in NAMED)
    if (modern or kind == GATEWAY) and url and model and environ.get(key_variable):
        return GatewaySampler(url, model, key_variable)
    if kind or modern:
        needs = ", ".join(f"AGENTIHOOKS_SAMPLING_{name}" for name in keys)
        print(
            f"[agentihooks] WARNING: {PREFIX} serves no brief; it takes {BORROW}, or a gateway with {needs} "
            "where the last one names a variable that is set.",
            file=sys.stderr,
        )
    return NoSampler()
