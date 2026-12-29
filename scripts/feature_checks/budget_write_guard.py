"""Live check that this install refuses a write that takes a doctrine file over its budget."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

LIMIT = 1_024


def _refused(checkout: Path, size: int) -> bool:
    from hooks.context.doctrine_write_guard import check
    from hooks.hook_manager import BlockAction

    path = checkout / "profiles" / "package" / "skills" / "probe" / "SKILL.md"
    content = f"---\nname: probe\ndescription: {'x' * size}\n---\n"
    try:
        check({"tool_name": "Write", "tool_input": {"file_path": str(path), "content": content}})
    except BlockAction as refusal:
        return f"skill_description would be {size} chars > limit {LIMIT}" in str(refusal)
    return False


def held() -> bool:
    """Whether a skill description one character over the limit is refused by kind and one at the limit passes."""
    with TemporaryDirectory() as folder:
        checkout = Path(folder)
        (checkout / ".git").mkdir()
        (checkout / "profiles" / "package").mkdir(parents=True)
        (checkout / "profiles" / "package" / "doctrine.yaml").write_text("version: 1\n")
        return _refused(checkout, LIMIT + 1) and not _refused(checkout, LIMIT)
