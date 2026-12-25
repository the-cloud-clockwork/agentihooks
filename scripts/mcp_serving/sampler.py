"""Where the brief of a doctrine search gets its words: nowhere by default, a model gateway, or the caller's own model.

The key of the gateway is read at the call from the variable the settings name, and never leaves this module.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, cast

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_context
from mcp.types import ClientCapabilities, SamplingCapability, SamplingMessage, TextContent

PREFIX = "AGENTIHOOKS_DOCTRINE_SAMPLER"
GATEWAY = "gateway"
BORROW = "borrow_caller_model"
NAMED = ("URL", "MODEL", "KEY_VARIABLE")
TOKENS = 200
SECONDS = 30
ANSWER_BYTES = 1 << 20
REFUSED = "this client lends no model: read the documents doctrine_lookup names instead"
UNREACHED = "the model gateway gave no usable answer: read the documents doctrine_lookup names instead"


class Sampler(Protocol):
    async def sample(self, system: str, text: str) -> str: ...


@dataclass(frozen=True)
class NoSampler:
    """The default: no model is configured, so nothing that needs one is served."""

    async def sample(self, system: str, text: str) -> str:
        raise ToolError(f"no model is configured: set {PREFIX}")


@dataclass(frozen=True)
class GatewaySampler:
    """A chat completions endpoint reached with the key in the named variable."""

    url: str
    model: str
    key_variable: str

    async def sample(self, system: str, text: str) -> str:
        return await asyncio.to_thread(self._ask, system, text)

    def _ask(self, system: str, text: str) -> str:
        from hooks.memory.embedding_process import no_redirect_opener
        from scripts.instruction_register.gateway import access_headers, checked_gateway_url

        messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
        payload = {"model": self.model, "temperature": 0, "max_tokens": TOKENS, "messages": messages}
        try:
            url = checked_gateway_url(self.url).rstrip("/")
            headers = {
                "Authorization": f"Bearer {os.environ[self.key_variable]}",
                "Content-Type": "application/json",
                "User-Agent": "agentihooks",
                **access_headers(url),
            }
            request = urllib.request.Request(url + "/chat/completions", json.dumps(payload).encode(), headers)
            with no_redirect_opener().open(request, timeout=SECONDS) as response:
                body = cast(dict[str, Any], json.loads(response.read(ANSWER_BYTES)))
            return str(body["choices"][0]["message"]["content"])
        except (OSError, ValueError, LookupError, TypeError):
            raise ToolError(UNREACHED) from None


@dataclass(frozen=True)
class CallerSampler:
    """The model of the calling client, refused unless that client offers it on a connection that can still ask."""

    async def sample(self, system: str, text: str) -> str:
        session = get_context().session
        lends = session.check_client_capability(ClientCapabilities(sampling=SamplingCapability()))
        if not lends or not session.can_send_request:
            raise ToolError(REFUSED)
        asked = [SamplingMessage(role="user", content=TextContent(type="text", text=text))]
        answer = await session.create_message(  # pyright: ignore[reportDeprecated]
            asked, max_tokens=TOKENS, system_prompt=system
        )
        if not isinstance(answer.content, TextContent):
            raise ToolError(REFUSED)
        return answer.content.text


def configured(environ: Mapping[str, str]) -> Sampler:
    """The sampler the settings name; an incomplete or unknown one is reported by name and serves none."""
    kind = environ.get(PREFIX, "").strip().lower()
    if kind == BORROW:
        return CallerSampler()
    url, model, key_variable = (environ.get(f"{PREFIX}_{name}", "").strip() for name in NAMED)
    if kind == GATEWAY and url and model and environ.get(key_variable):
        return GatewaySampler(url, model, key_variable)
    if kind:
        needs = ", ".join(f"{PREFIX}_{name}" for name in NAMED)
        print(
            f"[agentihooks] WARNING: {PREFIX} serves no brief; it takes {BORROW}, or {GATEWAY} with {needs} "
            "where the last one names a variable that is set.",
            file=sys.stderr,
        )
    return NoSampler()
