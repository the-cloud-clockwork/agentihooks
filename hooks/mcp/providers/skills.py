from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

from fastmcp.resources import Resource, ResourceTemplate, TextResource
from fastmcp.server.providers.skills import SkillsDirectoryProvider
from fastmcp.server.transforms import GetResourceNext, GetResourceTemplateNext, Transform
from fastmcp.utilities.versions import VersionSpec
from pydantic import AnyUrl

from hooks.doctrine.layers import Layer
from hooks.doctrine.loader import load

__all__ = ["skills_provider"]

PACKAGE_FEATURES_DIR = Path(__file__).resolve().parents[3] / "profiles" / "package"


def _front_door(layers: Sequence[Layer]) -> TextResource:
    front = load(layers).front_door
    return TextResource(
        uri=AnyUrl("skill://_front_door"),
        name="skill_front_door",
        mime_type="application/json",
        tags={"skill"},
        text=json.dumps(
            {"skills": [{"name": name, "roles": list(front.skill_roles.get(name, ()))} for name in front.skills]}
        ),
    )


def _home_front_door(root: Path) -> TextResource:
    from scripts.profiles.doctrine_check import home_layers

    return _front_door(home_layers(root))


class SkillTags(Transform):
    def __init__(self, front_door: TextResource | None = None) -> None:
        self.front_door = front_door

    async def _front(self) -> TextResource | None:
        if self.front_door is not None:
            return self.front_door
        from hooks.mcp._library import caller_home

        home = await caller_home()
        return await asyncio.to_thread(_home_front_door, home.root) if home is not None else None

    async def list_resources(self, resources: Sequence[Resource]) -> Sequence[Resource]:
        tagged = [resource.model_copy(update={"tags": resource.tags | {"skill"}}) for resource in resources]
        if front := await self._front():
            tagged.append(front)
        return tagged

    async def get_resource(
        self, uri: str, call_next: GetResourceNext, *, version: VersionSpec | None = None
    ) -> Resource | None:
        if uri == "skill://_front_door":
            return await self._front()
        resource = await call_next(uri, version=version)
        return resource.model_copy(update={"tags": resource.tags | {"skill"}}) if resource else None

    async def list_resource_templates(self, templates: Sequence[ResourceTemplate]) -> Sequence[ResourceTemplate]:
        return [template.model_copy(update={"tags": template.tags | {"skill"}}) for template in templates]

    async def get_resource_template(
        self, uri: str, call_next: GetResourceTemplateNext, *, version: VersionSpec | None = None
    ) -> ResourceTemplate | None:
        template = await call_next(uri, version=version)
        return template.model_copy(update={"tags": template.tags | {"skill"}}) if template else None


def skills_provider(layers: Sequence[Path]) -> SkillsDirectoryProvider:
    provider = SkillsDirectoryProvider(
        roots=[layer / ".claude" / "skills" for layer in layers] + [PACKAGE_FEATURES_DIR / "skills"], reload=False
    )
    front = _front_door(
        [Layer("package", PACKAGE_FEATURES_DIR), *(Layer(str(index), layer) for index, layer in enumerate(layers))]
    )
    provider.add_transform(SkillTags(front))
    return provider
