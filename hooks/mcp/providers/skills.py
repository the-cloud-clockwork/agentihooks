from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.server.providers.skills import SkillsDirectoryProvider
from fastmcp.server.transforms import GetResourceNext, GetResourceTemplateNext, Transform
from fastmcp.utilities.versions import VersionSpec

__all__ = ["skills_provider"]

PACKAGE_FEATURES_DIR = Path(__file__).resolve().parents[3] / "profiles" / "package"


class SkillTags(Transform):
    async def list_resources(self, resources: Sequence[Resource]) -> Sequence[Resource]:
        return [resource.model_copy(update={"tags": resource.tags | {"skill"}}) for resource in resources]

    async def get_resource(
        self, uri: str, call_next: GetResourceNext, *, version: VersionSpec | None = None
    ) -> Resource | None:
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
    provider.add_transform(SkillTags())
    return provider
