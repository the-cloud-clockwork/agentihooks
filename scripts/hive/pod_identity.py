"""Whether a hive names the pod that acts for it, and that pod's name. One switch for the hub, the controller, the hives
and the hive endpoint: while it is off none of them writes, sends or reads a pod name, because a host on a release that
predates the agent record's ``member`` field refuses a record that carries it."""

import os
from collections.abc import Mapping
from typing import Any

from scripts.hive import registry

SETTING = "AGENTIHOOKS_HIVE_POD_IDENTITY"
FIELD = "member"


def enabled(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get(SETTING, "true").strip().lower() in ("true", "1", "yes")


def name(environ: Mapping[str, str] = os.environ) -> str:
    """This process's pod, by the name the hive record lists it under; empty while the switch is off."""
    return registry.member_name() if enabled(environ) else ""


def own(environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The field that names this process's pod in what a hive sends; no field while the switch is off."""
    return {FIELD: pod} if (pod := name(environ)) else {}


def named(data: Mapping[str, Any]) -> str:
    """The pod a message names; empty when it names none and while the switch is off here."""
    return str(data.get(FIELD) or "") if enabled() else ""
