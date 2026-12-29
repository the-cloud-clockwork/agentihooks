"""Live check that the installed FastMCP and MCP SDK still offer every name and argument the disclosure plan relies on.
It is played in a new process, by the Python of the installed agentihooks command. The contract test reads its list
here."""

import importlib
import inspect
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
PROVIDER = "fastmcp.server.providers.Provider"
SKILLS = "fastmcp.server.providers.skills.SkillsDirectoryProvider"
AUTH = "fastmcp.server.auth"
FILTER = ("names", "keys", "version", "tags", "components")

CONTRACT: dict[str, tuple[str, tuple[str, ...]]] = {
    "Client(transport=FastMCP)": ("fastmcp.Client", ("transport",)),
    "Client(roots=)": ("fastmcp.Client", ("roots",)),
    "Client(elicitation_handler=)": ("fastmcp.Client", ("elicitation_handler",)),
    "Client(message_handler=)": ("fastmcp.Client", ("message_handler",)),
    "Client(log_handler=)": ("fastmcp.Client", ("log_handler",)),
    "Client(progress_handler=)": ("fastmcp.Client", ("progress_handler",)),
    "Client(mode=)": ("fastmcp.Client", ("mode",)),
    "client.initialize_result": ("fastmcp.Client.initialize_result", ()),
    "client.call_tool_mcp": ("fastmcp.Client.call_tool_mcp", ("name", "arguments")),
    "client.read_resource_mcp": ("fastmcp.Client.read_resource_mcp", ("uri",)),
    "client.get_prompt_mcp": ("fastmcp.Client.get_prompt_mcp", ("name", "arguments")),
    "client.complete": ("fastmcp.Client.complete", ("ref", "argument")),
    "Provider._list_tools": (f"{PROVIDER}._list_tools", ()),
    "Provider._get_tool": (f"{PROVIDER}._get_tool", ("name", "version")),
    "Provider._list_resources": (f"{PROVIDER}._list_resources", ()),
    "Provider._get_resource": (f"{PROVIDER}._get_resource", ("uri", "version")),
    "Provider._list_resource_templates": (f"{PROVIDER}._list_resource_templates", ()),
    "Provider._get_resource_template": (f"{PROVIDER}._get_resource_template", ("uri", "version")),
    "Provider._list_prompts": (f"{PROVIDER}._list_prompts", ()),
    "Provider._get_prompt": (f"{PROVIDER}._get_prompt", ("name", "version")),
    "Provider.lifespan": (f"{PROVIDER}.lifespan", ()),
    "Resource.from_function": ("fastmcp.resources.Resource.from_function", ("fn", "uri", "mime_type", "tags")),
    "ResourceTemplate.from_function with {path*}": (
        "fastmcp.resources.ResourceTemplate.from_function",
        ("fn", "uri_template"),
    ),
    "ResourceTemplate.from_function with {?q}": (
        "fastmcp.resources.ResourceTemplate.from_function",
        ("fn", "uri_template"),
    ),
    "ResourceResult": ("fastmcp.resources.ResourceResult", ("contents", "meta")),
    "ResourceContent": ("fastmcp.resources.ResourceContent", ("content", "mime_type", "meta")),
    "SkillsDirectoryProvider(roots, reload, main_file_name, supporting_files)": (
        SKILLS,
        ("roots", "reload", "main_file_name", "supporting_files"),
    ),
    "Visibility": ("fastmcp.server.transforms.Visibility", ("enabled", *FILTER)),
    "Namespace": ("fastmcp.server.transforms.Namespace", ("prefix",)),
    "ResourcesAsTools": ("fastmcp.server.transforms.ResourcesAsTools", ("provider",)),
    "PromptsAsTools": ("fastmcp.server.transforms.PromptsAsTools", ("provider",)),
    "BM25SearchTransform": (
        "fastmcp.server.transforms.search.BM25SearchTransform",
        ("max_results", "always_visible", "search_tool_name", "call_tool_name"),
    ),
    "mcp.enable": ("fastmcp.FastMCP.enable", (*FILTER, "only")),
    "mcp.disable": ("fastmcp.FastMCP.disable", FILTER),
    "ctx.enable_components": ("fastmcp.Context.enable_components", FILTER),
    "ctx.disable_components": ("fastmcp.Context.disable_components", FILTER),
    "ctx.reset_visibility": ("fastmcp.Context.reset_visibility", ()),
    "ctx.send_notification": ("fastmcp.Context.send_notification", ("notification",)),
    "get_http_headers": ("fastmcp.server.dependencies.get_http_headers", ("include_all", "include")),
    "InputRequiredResult": ("mcp.types.InputRequiredResult", ("input_requests", "request_state")),
    "ElicitRequest": ("mcp.types.ElicitRequest", ("params",)),
    "CreateMessageRequest": ("mcp.types.CreateMessageRequest", ("params",)),
    "sync_skills": ("fastmcp.utilities.skills.sync_skills", ("client", "target_dir", "overwrite")),
    "create_proxy": ("fastmcp.server.create_proxy", ("target",)),
    "TokenVerifier": (f"{AUTH}.TokenVerifier.verify_token", ("token",)),
    "StaticTokenVerifier": (f"{AUTH}.StaticTokenVerifier", ("tokens", "required_scopes")),
    "JWTVerifier": (f"{AUTH}.JWTVerifier", ("public_key", "jwks_uri", "issuer", "audience", "required_scopes")),
    "DebugTokenVerifier": (f"{AUTH}.DebugTokenVerifier", ("validate", "required_scopes")),
    "IntrospectionTokenVerifier": (
        f"{AUTH}.providers.introspection.IntrospectionTokenVerifier",
        ("introspection_url", "client_id", "client_secret"),
    ),
}


def found(dotted: str) -> object:
    parts = dotted.split(".")
    for size in range(len(parts), 0, -1):
        name = ".".join(parts[:size])
        try:
            held: object = importlib.import_module(name)
        except ModuleNotFoundError as missing:
            if missing.name is None or not f"{name}.".startswith(f"{missing.name}."):
                raise
            continue
        for part in parts[size:]:
            held = getattr(held, part)
        return held
    raise ImportError(dotted)


def lacks(dotted: str, arguments: Sequence[str]) -> list[str]:
    try:
        held: Any = found(dotted)
    except (ImportError, AttributeError):
        return [dotted]
    if not arguments:
        return []
    called = held.__init__ if inspect.isclass(held) else held
    taken = getattr(held, "model_fields", None) or inspect.signature(called).parameters
    return [name for name in arguments if name not in taken]


def probe() -> bool:
    """Whether the installed packages lack nothing of the contract."""
    return not any(lacks(dotted, arguments) for dotted, arguments in CONTRACT.values())


def read() -> bool:
    """Whether it holds in a new process that carries none of the session's settings."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.fastmcp_api_contract"],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
