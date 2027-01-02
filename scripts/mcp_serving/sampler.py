"""Where the brief of a doctrine search gets its words: a model gateway, and nowhere by default.

For the caller's own model this server writes nothing: the prompt `brief` is served in the resource's place.

The key of the gateway is read at the call from the variable the settings name, and never leaves this module.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from fastmcp.exceptions import ToolError

PREFIX = "AGENTIHOOKS_DOCTRINE_SAMPLER"
GATEWAY = "gateway"
BORROW = "borrow_caller_model"
NAMED = ("URL", "MODEL", "KEY_VARIABLE")
TOKENS = 200
SECONDS = 30
UNSET = f"no model is configured: set {PREFIX}"
OWN_MODEL = "this client's own model writes the brief: get prompt brief"
UNREACHED = "the model gateway gave no usable answer: read resource doctrine://index?q=<words> instead"


@dataclass(frozen=True)
class NoSampler:
    reason: str = UNSET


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
            key = os.environ[self.key_variable]
            async with (
                httpx.AsyncClient(follow_redirects=False) as transport,
                AsyncAnthropic(
                    base_url=url,
                    api_key=key,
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
                if not text or key in text:
                    raise ToolError(UNREACHED)
                return text
        except Exception:
            raise ToolError(UNREACHED) from None


@dataclass(frozen=True)
class CallerSampler:
    reason: str = OWN_MODEL


def configured(environ: Mapping[str, str]) -> GatewaySampler | NoSampler | CallerSampler:
    from hooks.config import sampling_settings

    kind = environ.get(PREFIX, "").strip().lower()
    if kind == BORROW:
        return CallerSampler()
    keys = ("BASE_URL", "MODEL", "API_KEY_ENV")
    values = sampling_settings(environ)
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


def refusal(environ: Mapping[str, str]) -> str:
    """Why this server writes no brief, "" where a model gateway does."""
    chosen = configured(environ)
    return chosen.reason if isinstance(chosen, NoSampler | CallerSampler) else ""


def lends(environ: Mapping[str, str]) -> bool:
    """Whether the caller's own model writes the brief, from the prompt."""
    return isinstance(configured(environ), CallerSampler)


async def complete(environ: Mapping[str, str], system: str, prompt: str, max_tokens: int) -> str:
    chosen = configured(environ)
    if isinstance(chosen, NoSampler | CallerSampler):
        raise ToolError(chosen.reason)
    return await chosen.complete(system, prompt, max_tokens)
