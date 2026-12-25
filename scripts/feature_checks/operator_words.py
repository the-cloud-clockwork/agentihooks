"""Live check that the operator rules this session has loaded still say what he meant, read from its own profile
home."""

import os
from collections.abc import Mapping

SAID = {
    "rule/operator-behavior": (
        "operator/master panes unchanged",
        "sentence 1=context",
        "keep threads",
        "Honest opinion, not summary",
        "OTel/Grafana",
    ),
    "rule/operator-protections": ("unsure agent asks its master and goes on", "the question expert"),
}


def kept(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether both rules are loaded and hold every one of their words."""
    from scripts.profiles import doctrine

    home = doctrine.session_home(environ)
    if home is None:
        return False
    texts = doctrine.texts(home)
    return all(word in texts.get(rule, "") for rule, words in SAID.items() for word in words)
