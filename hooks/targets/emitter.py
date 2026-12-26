"""Single choke point for context output back to the host CLI.

Claude Code concatenates every raw stdout line into injected context, so
handlers can print as many times as they like. Codex and Copilot parse hook
stdout as ONE JSON object — multiple prints would corrupt it. Under those
targets, context is buffered here across the whole hook process and flushed
exactly once, as a single ``hookSpecificOutput.additionalContext`` envelope,
by ``main()`` right before exit. Events with no context channel on the target
(codex PreToolUse) drop the buffer with a log line instead.

Invariant: the module-global buffer never survives past the request it was
built for. ``flush()`` clears it on the success path; ``drain()`` clears it
on every other path (a ``BlockAction``, or any other exception) so content
buffered for one event can never leak into the next event's envelope.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import suppress

from hooks.targets import buffers_single_envelope
from hooks.targets.capabilities import can_inject_context
from hooks.targets.capabilities import context_cap_bytes as capability_cap

_buffer: list[tuple[str, str]] = []
_told: list[tuple[str, Callable[[], None]]] = []
_forced = False
_plain = False
_hook_fields: dict = {}
_top_fields: dict = {}


def force_buffer(plain: bool = False) -> None:
    """Buffer on a target that normally prints raw (claude).

    A PreToolUse decision envelope is only parsed when it is the whole of
    stdout, so every context line printed ahead of it would discard it.
    *plain* flushes as raw stdout instead, for events that inject it as is.
    """
    global _forced, _plain
    _forced = True
    _plain = plain


def forced() -> bool:
    return _forced


def buffer_context(content: str, kind: str = "other") -> None:
    """Queue *content* for the single end-of-process flush, ranked by *kind*."""
    _buffer.append((kind, content))


def has_buffered() -> bool:
    return bool(_buffer)


def set_fields(hook_specific: dict | None = None, top_level: dict | None = None) -> None:
    """Queue extra envelope keys (``updatedToolOutput``, ``decision``) for ``flush()``."""
    _hook_fields.update(hook_specific or {})
    _top_fields.update(top_level or {})


def drain() -> str:
    """Return the buffered content joined, and clear the buffer.

    The exception-path counterpart to ``flush()``: where ``flush()`` emits
    the buffer as the terminal stdout envelope on success, ``drain()`` pulls
    the content out (for a caller to fold into a stderr message, a log line,
    etc.) without emitting anything itself, and always leaves the buffer
    empty. Safe to call when nothing is buffered — returns ``""``.
    """
    _hook_fields.clear()
    _top_fields.clear()
    return "\n".join(text for _, text in drain_blocks())


def drain_blocks() -> list[tuple[str, str]]:
    """Return the buffered (kind, content) blocks, and clear the buffer."""
    blocks = list(_buffer)
    _buffer.clear()
    _told.clear()
    return blocks


def drain_for_block() -> str:
    """Return the buffered content to fold into a block message; plain stdout context is dropped."""
    content = drain()
    return "" if _plain else content


def when_last_sent(told: Callable[[], None]) -> None:
    """Call *told* once the text injected last leaves this hook whole: now when it was printed, else at the flush."""
    if _buffer:
        _told.append((_buffer[-1][1], told))
    else:
        told()


def flush(event_name: str) -> None:
    """Emit the buffered context as one JSON envelope. No-op when empty.

    Clears the buffer unconditionally once there is content to flush — see
    the module invariant above.
    """
    waiting = list(_told)
    _told.clear()
    sent = _emit(event_name)
    for text, told in waiting:
        if text in sent:
            with suppress(OSError, ValueError, TypeError, AttributeError):
                told()


def _emit(event_name: str) -> str:
    """Print the buffered context and return the text that went out."""
    if not _buffer and not _hook_fields and not _top_fields:
        return ""
    from hooks.context.injection_budget import budget_chars, fit

    content = fit(drain_blocks(), budget_chars())
    hook_fields, top_fields = dict(_hook_fields), dict(_top_fields)
    _hook_fields.clear()
    _top_fields.clear()
    if _forced and _plain:
        if content:
            print(content)
        return content
    if not buffers_single_envelope() and not _forced:
        # Nothing forced buffering on this Claude event; print as is.
        if content:
            print(content)
        return content
    if content and not can_inject_context(event_name):
        from hooks.common import log
        from hooks.targets import current_target

        log(
            "emitter: context dropped — no context channel for event on target",
            {"event": event_name, "target": current_target(), "chars": len(content)},
        )
        content = ""
    if not content and not hook_fields and not top_fields:
        return ""
    cap = capability_cap(event_name)
    if cap is not None and len(content.encode()) > cap:
        marker = "\n[truncated at the host's additionalContext limit]"
        room = max(0, cap - len(marker.encode()))
        content = content.encode()[:room].decode("utf-8", errors="ignore") + marker

    from hooks.targets import current_target

    # Copilot reads TOP-LEVEL ``additionalContext`` only — the nested claude
    # shape is silently ignored (proven live on v1.0.80: a top-level canary
    # reached the model, a hookSpecificOutput-nested one did not). Codex
    # clones claude's nested contract.
    if current_target() == "copilot":
        if content:
            print(json.dumps({"additionalContext": content}))
        return content
    specific = {"hookEventName": event_name, **({"additionalContext": content} if content else {}), **hook_fields}
    out = dict(top_fields)
    if len(specific) > 1:
        out["hookSpecificOutput"] = specific
    print(json.dumps(out))
    return content
