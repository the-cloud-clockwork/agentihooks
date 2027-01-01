"""Live check that a verdict store whose buckets are refused closes its bus client and passes the refusal on, asked of
the installed lab over a made up bus."""

from typing import Any, cast
from unittest.mock import Mock, patch


def closed() -> bool:
    """Whether a refused bucket closes the client once and keeps its error, and an opened store keeps its client."""
    from scripts.ci_lab import verdict_bus
    from scripts.events import factory

    unused, environ = cast(Any, None), {verdict_bus.SWITCH: "true"}
    refused, served = Mock(), Mock()
    refusal = PermissionError("the probe login may not read this bucket")
    refused.state.side_effect = refusal
    with patch.object(factory, "open_bus", side_effect=[refused, served]):
        try:
            verdict_bus.opened(environ, unused, unused)
        except PermissionError as error:
            told = error is refusal
        else:
            return False
        verdict_bus.opened(environ, unused, unused)
    return told and refused.close.call_count == 1 and served.close.call_count == 0
