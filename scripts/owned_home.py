"""The folder of the ownership registry. Every test of the suite resolves it, so an edit here reruns every test."""

import os
from pathlib import Path

from scripts.platform_compat import account_home


def state_home(home: Path | None = None) -> Path:
    if home is not None:
        return home
    value = os.environ.get("AGENTIHOOKS_OWNED_REGISTRY_HOME")
    root = Path(value) if value is not None else account_home() / ".agentihooks"
    if not root.is_absolute():
        raise ValueError("ownership registry needs an absolute home")
    return root
