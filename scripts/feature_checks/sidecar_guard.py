"""Live check that this install refuses an edit that takes a doctrine digest over its limit."""

from __future__ import annotations

import json

DIGEST_LIMIT = 400


def _refused(size: int) -> bool:
    from hooks.context.sidecar_size import check
    from hooks.hook_manager import BlockAction

    content = json.dumps({"version": 1, "sections": {"rule/probe": {"digest": "x" * size}}})
    written = {"file_path": "/absent/doctrine.yaml", "content": content}
    try:
        check({"tool_name": "Write", "tool_input": written})
    except BlockAction as refusal:
        return "the digest of rule/probe" in str(refusal)
    return False


def held() -> bool:
    """Whether a digest one character over the limit is refused by name and one at the limit passes."""
    return _refused(DIGEST_LIMIT + 1) and not _refused(DIGEST_LIMIT)
