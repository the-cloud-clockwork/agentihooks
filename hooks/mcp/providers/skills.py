from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastmcp.server.providers.skills import SkillsDirectoryProvider

__all__ = ["skills_provider"]

PACKAGE_FEATURES_DIR = Path(__file__).resolve().parents[3] / "profiles" / "package"


def skills_provider(layers: Sequence[Path]) -> SkillsDirectoryProvider:
    from fastmcp.server.providers.skills import SkillsDirectoryProvider

    from hooks.doctrine.layers import Layer
    from scripts.mcp_serving.skills import SkillTags, front_door_resource

    provider = SkillsDirectoryProvider(
        roots=[layer / ".claude" / "skills" for layer in layers] + [PACKAGE_FEATURES_DIR / "skills"], reload=False
    )
    front = front_door_resource(
        [Layer("package", PACKAGE_FEATURES_DIR), *(Layer(str(index), layer) for index, layer in enumerate(layers))]
    )
    provider.add_transform(SkillTags(front))
    return provider
