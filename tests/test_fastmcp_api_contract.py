"""The FastMCP and MCP SDK names, arguments and behaviours the disclosure plan relies on, each answered in its report."""

import asyncio
import importlib
import inspect
import re
import sys
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

REPORT = Path(__file__).resolve().parents[1] / "evidence" / "disclosure" / "fastmcp-4.1.1-api.md"
ROW = re.compile(r"^\| `([^`]+)` \| (yes|no) \|", re.M)
MEMORY = re.compile(r"^\| `import fastmcp` \| \d+\.\d MiB \|", re.M)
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


def _runs_on(installed: str) -> bool:
    return int(installed.split(".")[0]) >= 4


def _installed() -> str:
    try:
        return version("fastmcp")
    except PackageNotFoundError:
        return "0"


@pytest.fixture
def fastmcp_4() -> None:
    if not _runs_on(_installed()):
        pytest.skip(f"the contract holds from FastMCP 4, installed is {_installed()}")


needs_fastmcp_4 = pytest.mark.usefixtures("fastmcp_4")


def _found(dotted: str) -> object:
    parts = dotted.split(".")
    for size in range(len(parts), 0, -1):
        name = ".".join(parts[:size])
        try:
            found: object = importlib.import_module(name)
        except ModuleNotFoundError as missing:
            if missing.name is None or not f"{name}.".startswith(f"{missing.name}."):
                raise
            continue
        for part in parts[size:]:
            found = getattr(found, part)
        return found
    raise ImportError(dotted)


def _lacks(dotted: str, arguments: Sequence[str]) -> list[str]:
    try:
        found: Any = _found(dotted)
    except (ImportError, AttributeError):
        return [dotted]
    if not arguments:
        return []
    called = found.__init__ if inspect.isclass(found) else found
    taken = getattr(found, "model_fields", None) or inspect.signature(called).parameters
    return [name for name in arguments if name not in taken]


def _answers() -> dict[str, str]:
    return dict(ROW.findall(REPORT.read_text()))


def _relies_on(*apis: str) -> None:
    answers = _answers()
    assert {api: answers.get(api) for api in apis} == dict.fromkeys(apis, "yes")


@pytest.mark.feature("fastmcp-api-contract")
@pytest.mark.parametrize(
    ("installed", "runs"),
    [("0", False), ("2.14.3", False), ("3.4.17", False), ("4.0.0", True), ("4.1.1", True), ("10.0.0", True)],
)
def test_the_contract_is_skipped_only_below_fastmcp_4(installed: str, runs: bool) -> None:
    assert _runs_on(installed) is runs


@pytest.mark.parametrize(("installed", "skipped"), [("3.4.17", True), ("4.1.1", False)])
def test_the_gate_every_contract_test_uses_skips_an_older_release(
    installed: str, skipped: bool, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_installed", lambda: installed)
    try:
        request.getfixturevalue("fastmcp_4")
        reason = ""
    except pytest.skip.Exception as skip:
        reason = str(skip)
    assert reason == ("the contract holds from FastMCP 4, installed is 3.4.17" if skipped else "")


@pytest.mark.feature("fastmcp-api-contract")
def test_a_missing_name_and_a_missing_argument_are_found() -> None:
    assert _lacks("json.dumps", ["obj", "indent"]) == []
    assert _lacks("json.dumps", ["obj", "planted"]) == ["planted"]
    assert _lacks("json.planted", []) == ["json.planted"]
    assert _lacks("planted_package.name", ["obj"]) == ["planted_package.name"]


@pytest.mark.feature("fastmcp-api-contract")
def test_the_report_answers_every_api_of_the_contract_and_the_import_memory() -> None:
    text = REPORT.read_text()
    assert sorted(api for api, _ in ROW.findall(text)) == sorted(CONTRACT)
    assert MEMORY.search(text)


@needs_fastmcp_4
@pytest.mark.parametrize("api", CONTRACT)
def test_the_installed_release_has_each_api_as_the_report_answers(api: str) -> None:
    assert ("no" if _lacks(*CONTRACT[api]) else "yes") == _answers()[api]


@needs_fastmcp_4
async def test_a_handshake_client_answers_roots_and_elicitation_and_hears_every_notification() -> None:
    import mcp.types as types
    from fastmcp import Client, Context, FastMCP
    from fastmcp.client.elicitation import ElicitResult

    _relies_on(
        "Client(transport=FastMCP)",
        "Client(roots=)",
        "Client(elicitation_handler=)",
        "Client(message_handler=)",
        "Client(log_handler=)",
        "Client(progress_handler=)",
        "Client(mode=)",
        "client.initialize_result",
        "client.call_tool_mcp",
        "ctx.send_notification",
    )
    server = FastMCP("contract")
    logged: list[Any] = []
    progressed: list[tuple[float, float | None]] = []
    heard: list[str] = []
    listed = asyncio.Event()

    @server.tool
    async def ask(ctx: Context) -> str:
        answer = await ctx.elicit("go?", response_type=bool)
        await ctx.info("noted")
        await ctx.report_progress(1, 2)
        await ctx.send_notification(types.ToolListChangedNotification())
        roots = await ctx.session.list_roots()
        return f"{getattr(answer, 'data', None)} {roots.roots[0].uri}"

    async def elicit(message: str, response_type: Any, params: Any, context: Any) -> Any:
        return ElicitResult(action="accept", content=response_type(value=message == "go?"))

    async def log(message: Any) -> None:
        logged.append(message.data["msg"])

    async def progress(done: float, total: float | None, message: str | None) -> None:
        progressed.append((done, total))

    async def hear(message: Any) -> None:
        heard.append(type(message).__name__)
        if isinstance(message, types.ToolListChangedNotification):
            listed.set()

    client = Client(
        transport=server,
        roots=["file:///repo"],
        elicitation_handler=elicit,
        message_handler=hear,
        log_handler=log,
        progress_handler=progress,
        mode="legacy",
    )
    async with client:
        assert client.initialize_result is not None
        assert client.initialize_result.server_info.name == "contract"
        result = await client.call_tool_mcp("ask", {})
        await asyncio.wait_for(listed.wait(), 30)
    assert isinstance(result.content[0], types.TextContent)
    assert result.content[0].text == "True file:///repo"
    assert (logged, progressed) == (["noted"], [(1, 2)])
    assert "ToolListChangedNotification" in heard


@needs_fastmcp_4
async def test_a_tool_asks_a_modern_client_for_an_answer_and_for_its_model() -> None:
    import mcp.types as types
    from fastmcp import Client, Context, FastMCP
    from fastmcp.client.elicitation import ElicitResult

    _relies_on("InputRequiredResult", "ElicitRequest", "CreateMessageRequest")
    server = FastMCP("modern")
    form = types.ElicitRequestFormParams(
        message="sure?", requested_schema={"type": "object", "properties": {"value": {"type": "boolean"}}}
    )
    said = types.SamplingMessage(role="user", content=types.TextContent(type="text", text="hello"))
    asks: dict[str, Any] = {
        "confirm": types.ElicitRequest(params=form),
        "borrow": types.CreateMessageRequest(params=types.CreateMessageRequestParams(messages=[said], max_tokens=5)),
    }

    @server.tool
    async def need(kind: str, ctx: Context) -> Any:
        if ctx.input_responses:
            return str(ctx.input_responses[kind])
        return types.InputRequiredResult(input_requests={kind: asks[kind]})

    async def elicit(message: str, response_type: Any, params: Any, context: Any) -> Any:
        return ElicitResult(action="accept", content={"value": True})

    async def sample(messages: Any, params: Any, context: Any) -> str:
        return "borrowed words"

    async with Client(server, elicitation_handler=elicit, sampling_handler=sample) as client:
        assert (client.protocol_version, client.initialize_result) == ("2026-07-28", None)
        answers = [await client.call_tool_mcp("need", {"kind": kind}) for kind in asks]
    texts = [answer.content[0].text for answer in answers if isinstance(answer.content[0], types.TextContent)]
    assert "'value': True" in texts[0]
    assert "borrowed words" in texts[1]


@needs_fastmcp_4
async def test_resources_templates_prompts_and_completions_answer_in_protocol_types() -> None:
    import mcp.types as types
    from fastmcp import Client, FastMCP
    from fastmcp.resources import Resource, ResourceContent, ResourceResult, ResourceTemplate

    _relies_on(
        "client.read_resource_mcp",
        "client.get_prompt_mcp",
        "client.complete",
        "Resource.from_function",
        "ResourceTemplate.from_function with {path*}",
        "ResourceTemplate.from_function with {?q}",
        "ResourceResult",
        "ResourceContent",
    )
    server = FastMCP("reads")

    def index() -> ResourceResult:
        return ResourceResult([ResourceContent("body", mime_type="text/markdown", meta={"etag": "1"})])

    def page(path: str, depth: str = "1") -> str:
        return f"{path}@{depth}"

    server.add_resource(Resource.from_function(index, uri="doc://index", name="index"))
    server.add_template(ResourceTemplate.from_function(page, uri_template="doc://page/{path*}{?depth}", name="page"))

    @server.prompt
    def hello(name: str) -> str:
        return f"hi {name}"

    @server.completion
    async def fill(ref: Any, argument: Any, context: Any) -> list[str] | None:
        return ["ada", "alan"] if argument.name == "name" else None

    async with Client(server) as client:
        read = [(await client.read_resource_mcp(f"doc://{path}")).contents[0] for path in ("index", "page/a/b?depth=3")]
        short = (await client.read_resource_mcp("doc://page/a/b")).contents[0]
        prompt = (await client.get_prompt_mcp("hello", {"name": "ada"})).messages[0].content
        reference = types.PromptReference(type="ref/prompt", name="hello")
        completion = await client.complete(reference, {"name": "name", "value": "a"})
    assert (read[0].mime_type, read[0].meta) == ("text/markdown", {"etag": "1"})
    texts = [part.text for part in (*read, short) if isinstance(part, types.TextResourceContents)]
    assert texts == ["body", "a/b@3", "a/b@1"]
    assert isinstance(prompt, types.TextContent)
    assert prompt.text == "hi ada"
    assert completion.values == ["ada", "alan"]


@needs_fastmcp_4
async def test_a_custom_provider_serves_every_kind_under_its_namespace_within_its_lifespan() -> None:
    from fastmcp import Client, FastMCP
    from fastmcp.prompts import Prompt
    from fastmcp.resources import Resource, ResourceTemplate
    from fastmcp.server.providers import Provider
    from fastmcp.server.transforms import Namespace
    from fastmcp.tools import Tool

    _relies_on("Namespace", *(api for api in CONTRACT if api.startswith("Provider.")))
    seen: list[str] = []

    def plain() -> str:
        return "plain"

    def echo(word: str) -> str:
        return word

    tool = Tool.from_function(plain, name="t")
    resource = Resource.from_function(plain, uri="own://r", name="r")
    template = ResourceTemplate.from_function(echo, uri_template="own://m/{word}", name="m")
    prompt = Prompt.from_function(plain, name="p")

    class Own(Provider):
        async def _list_tools(self) -> Sequence[Tool]:
            return [tool]

        async def _get_tool(self, name: str, version: Any = None) -> Tool | None:
            return tool if name == "t" else None

        async def _list_resources(self) -> Sequence[Resource]:
            return [resource]

        async def _get_resource(self, uri: str, version: Any = None) -> Resource | None:
            return resource if uri == "own://r" else None

        async def _list_resource_templates(self) -> Sequence[ResourceTemplate]:
            return [template]

        async def _get_resource_template(self, uri: str, version: Any = None) -> ResourceTemplate | None:
            return template if uri.startswith("own://m/") else None

        async def _list_prompts(self) -> Sequence[Prompt]:
            return [prompt]

        async def _get_prompt(self, name: str, version: Any = None) -> Prompt | None:
            return prompt if name == "p" else None

        @asynccontextmanager
        async def lifespan(self) -> AsyncGenerator[None]:
            seen.append("up")
            yield
            seen.append("down")

    own = Own()
    own.add_transform(Namespace("ns"))
    async with Client(FastMCP("host", providers=[own])) as client:
        assert seen == ["up"]
        assert [item.name for item in await client.list_tools()] == ["ns_t"]
        assert [str(item.uri) for item in await client.list_resources()] == ["own://ns/r"]
        assert [item.uri_template for item in await client.list_resource_templates()] == ["own://ns/m/{word}"]
        assert [item.name for item in await client.list_prompts()] == ["ns_p"]
        assert (await client.call_tool("ns_t")).data == "plain"
        reads = [await client.read_resource(uri) for uri in ("own://ns/r", "own://ns/m/word")]
        assert [getattr(read[0], "text", None) for read in reads] == ["plain", "word"]
        assert getattr((await client.get_prompt("ns_p")).messages[0].content, "text", None) == "plain"
    assert seen == ["up", "down"]


@needs_fastmcp_4
async def test_a_skills_folder_is_listed_read_through_tools_and_synced(tmp_path: Path) -> None:
    from fastmcp import Client, FastMCP
    from fastmcp.server.transforms import PromptsAsTools, ResourcesAsTools

    skills: Any = _found(SKILLS)
    sync: Any = _found("fastmcp.utilities.skills.sync_skills")
    _relies_on(
        "SkillsDirectoryProvider(roots, reload, main_file_name, supporting_files)",
        "ResourcesAsTools",
        "PromptsAsTools",
        "sync_skills",
    )
    folder = tmp_path / "skills" / "demo"
    folder.mkdir(parents=True)
    main = "---\nname: demo\ndescription: A demo skill.\n---\nbody\n"
    (folder / "SKILL.md").write_text(main)
    (folder / "extra.md").write_text("more\n")
    server = FastMCP("skills")
    server.add_provider(
        skills(roots=[folder.parent], reload=False, main_file_name="SKILL.md", supporting_files="resources")
    )
    server.add_transform(ResourcesAsTools(server))
    server.add_transform(PromptsAsTools(server))
    async with Client(server) as client:
        uris = {str(item.uri) for item in await client.list_resources()}
        tools = {item.name for item in await client.list_tools()}
        read = await client.call_tool("read_resource", {"uri": "skill://demo/SKILL.md"})
        await sync(client, tmp_path / "synced")
    assert uris == {"skill://demo/SKILL.md", "skill://demo/_manifest", "skill://demo/extra.md"}
    assert tools == {"list_resources", "read_resource", "list_prompts", "get_prompt"}
    assert getattr(read.content[0], "text", None) == main
    synced = {path.name: path.read_text() for path in (tmp_path / "synced" / "demo").iterdir()}
    assert synced == {"SKILL.md": main, "extra.md": "more\n"}


@needs_fastmcp_4
async def test_components_are_shown_and_hidden_by_server_by_transform_and_by_session() -> None:
    from fastmcp import Client, Context, FastMCP
    from fastmcp.server.transforms import Visibility

    _relies_on(
        "Visibility",
        "mcp.enable",
        "mcp.disable",
        "ctx.enable_components",
        "ctx.disable_components",
        "ctx.reset_visibility",
    )
    server = FastMCP("visible")

    @server.tool(tags={"a"})
    def one() -> str:
        return "1"

    @server.tool(tags={"b"})
    def two() -> str:
        return "2"

    @server.tool
    async def show(ctx: Context) -> None:
        await ctx.enable_components(names={"two"}, components={"tool"})

    @server.tool
    async def hide(ctx: Context) -> None:
        await ctx.disable_components(names={"one"}, components={"tool"})

    @server.tool
    async def reset(ctx: Context) -> None:
        await ctx.reset_visibility()

    async def names(client: Client[Any]) -> set[str]:
        return {item.name for item in await client.list_tools()} - {"show", "hide", "reset"}

    server.disable(tags={"b"})
    async with Client(server, mode="legacy") as client, Client(server, mode="legacy") as other:
        states = [await names(client)]
        for step in ("show", "hide"):
            await client.call_tool(step)
            states.append(await names(client))
        assert await names(other) == {"one"}
        await client.call_tool("reset")
        states.append(await names(client))
    assert states == [{"one"}, {"one", "two"}, {"two"}, {"one"}]
    server.enable(names={"two"}, only=True)
    async with Client(server) as client:
        assert [item.name for item in await client.list_tools()] == ["two"]
    server.add_transform(Visibility(False, names={"two"}))
    async with Client(server) as client:
        assert await client.list_tools() == []


@needs_fastmcp_4
async def test_the_search_transform_finds_and_calls_a_tool_it_does_not_list() -> None:
    from fastmcp import Client, FastMCP
    from fastmcp.server.transforms.search import BM25SearchTransform

    _relies_on("BM25SearchTransform")
    server = FastMCP("search")

    @server.tool
    def send_mail() -> str:
        """Send an email message."""
        return "sent"

    @server.tool
    def add() -> str:
        """Add two numbers."""
        return "sum"

    server.add_transform(BM25SearchTransform(max_results=1, always_visible=["add"]))
    async with Client(server) as client:
        listed = {item.name for item in await client.list_tools()}
        found = getattr((await client.call_tool("search_tools", {"query": "email"})).content[0], "text", "")
        called = await client.call_tool("call_tool", {"name": "send_mail", "arguments": {}})
    assert listed == {"add", "search_tools", "call_tool"}
    assert "send_mail" in found
    assert getattr(called.content[0], "text", None) == "sent"


@needs_fastmcp_4
async def test_a_proxy_forwards_to_the_server_behind_it() -> None:
    from fastmcp import Client, FastMCP
    from fastmcp.server import create_proxy

    _relies_on("create_proxy")
    server = FastMCP("behind")

    @server.tool
    def ping() -> str:
        return "pong"

    async with Client(create_proxy(server, name="front")) as client:
        assert (await client.call_tool("ping")).data == "pong"


@needs_fastmcp_4
async def test_a_token_verifier_guards_http_and_the_headers_leave_the_token_out() -> None:
    from fastmcp import FastMCP
    from fastmcp.server import auth
    from fastmcp.server.dependencies import get_http_headers
    from fastmcp.utilities.tests import asgi_client
    from mcp import MCPError

    kinds = ("StaticTokenVerifier", "JWTVerifier", "DebugTokenVerifier", "IntrospectionTokenVerifier")
    _relies_on("get_http_headers", "TokenVerifier", *kinds)
    found: list[Any] = [_found(CONTRACT[kind][0]) for kind in kinds]
    assert all(issubclass(kind, auth.TokenVerifier) for kind in found)
    verifier = found[0]({"known": {"client_id": "seat", "scopes": ["read"]}}, required_scopes=["read"])
    server = FastMCP("guarded", auth=verifier)

    @server.tool
    def headers() -> list[bool]:
        default, asked = get_http_headers(), get_http_headers(include={"authorization"})
        return [default.get("x-seat") == "eng", "authorization" in default, "authorization" in asked]

    assert get_http_headers() == {}
    async with asgi_client(server, headers={"x-seat": "eng"}, auth="known") as client:
        assert (await client.call_tool("headers")).data == [True, False, True]
    with pytest.raises(MCPError, match="error response"):
        async with asgi_client(server, auth="unknown"):
            pass
