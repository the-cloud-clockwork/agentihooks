"""Whether a launch may use the registered quota accounts at all."""

from collections.abc import Mapping

ENV = "AGENTIHOOKS_QUOTA_POOL"
_OFF = frozenset({"false", "0", "no"})


def enabled(environ: Mapping[str, str]) -> bool:
    return environ.get(ENV, "").strip().lower() not in _OFF
