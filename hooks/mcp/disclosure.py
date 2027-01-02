"""Disclosure MCP category: the caller's documents, skills, templates and prompts by address.

Harnesses that browse resources and prompts use them directly; the others use the tools of `scripts.mcp_serving.bridge`.
"""

from typing import Any

from hooks.mcp._tags import DOCTRINE, SKILL


def register(mcp: Any) -> None:
    """Register the category."""
    from scripts.mcp_serving import content
    from scripts.mcp_serving.visibility import Tagged

    skills = content.HomeSkills()
    skills.add_transform(Tagged(SKILL))
    mcp.add_provider(content.DoctrineProvider())
    mcp.add_provider(skills)
    document = mcp.resource(content.TEMPLATE, name="doctrine_document", mime_type=content.MARKDOWN, tags={DOCTRINE})
    document(content.read_document)
    mcp.completion(content.complete)
