# FastMCP 4.1.1 API contract

Every API the progressive disclosure plan names is present in FastMCP 4.1.1: 49 yes, 0 no. Some carry a
limit that decides how later tasks may use them; the section [Limits](#limits) lists each one.

| Measured | Value |
|---|---|
| Date | 28 December 2026 |
| Release under test | `fastmcp` 4.1.1 with `mcp` 2.4.1 from the package index, in a scratch virtual environment |
| Python | 3.12.12 on Linux x86_64 |
| Compared with | `fastmcp` 4.2.11 with `mcp` 2.4.1, the pair this repository locks, and `fastmcp` 3.4.17 with `mcp` 1.30.0 |
| Contract | `tests/test_fastmcp_api_contract.py`, issue #17619 |

The plan was written before the move to FastMCP 4. The repository now locks 4.2.11, so CI runs the contract on that
release and skips it only below version 4.

## Answers

Yes means the name resolves and takes the arguments the plan passes. The last column says what was seen when it was
called, or that only the name and arguments were checked.

### Client

| API | 4.1.1 | What was seen |
|---|---|---|
| `Client(transport=FastMCP)` | yes | The argument accepts a server object and connects in memory |
| `Client(roots=)` | yes | A list of URIs; a tool reads it with `ctx.session.list_roots()` on a handshake connection. `ctx.list_roots` does not exist |
| `Client(elicitation_handler=)` | yes | Called with message, response type, parameters and context; answers `ctx.elicit` and `InputRequiredResult` |
| `Client(message_handler=)` | yes | Receives log, progress and list changed notifications |
| `Client(log_handler=)` | yes | Receives `ctx.info`; the text is under `data["msg"]` |
| `Client(progress_handler=)` | yes | Receives progress, total and message from `ctx.report_progress` |
| `Client(mode=)` | yes | `"auto"` is the default and negotiates 2026-07-28; `"legacy"` forces the handshake and gives 2025-11-25 |
| `client.initialize_result` | yes | Filled on a handshake connection only, see limit 1 |
| `client.call_tool_mcp` | yes | Takes `name` and `arguments`, returns the protocol's `CallToolResult` |
| `client.read_resource_mcp` | yes | Takes `uri`, returns `ReadResourceResult` |
| `client.get_prompt_mcp` | yes | Takes `name` and `arguments`, returns `GetPromptResult` |
| `client.complete` | yes | Takes `ref` and `argument`, returns the values of the server's `completion` handler |

### Provider

| API | 4.1.1 | What was seen |
|---|---|---|
| `Provider._list_tools` | yes | Overridden in a custom provider and served by the host |
| `Provider._get_tool` | yes | Takes `name` and `version`; its tool was called |
| `Provider._list_resources` | yes | Overridden and served |
| `Provider._get_resource` | yes | Takes `uri` and `version`; its resource was read |
| `Provider._list_resource_templates` | yes | Overridden and served |
| `Provider._get_resource_template` | yes | Takes `uri` and `version`; its template was read |
| `Provider._list_prompts` | yes | Overridden and served |
| `Provider._get_prompt` | yes | Takes `name` and `version`; its prompt was rendered |
| `Provider.lifespan` | yes | An async context manager entered before the first request and left when the server stops |

### Resources and skills

| API | 4.1.1 | What was seen |
|---|---|---|
| `Resource.from_function` | yes | Takes `fn`, `uri`, `name`, `mime_type`, `tags` and `meta` |
| `ResourceTemplate.from_function with {path*}` | yes | A path of several segments reaches the function whole |
| `ResourceTemplate.from_function with {?q}` | yes | A query argument is passed; left out, the function's default holds |
| `ResourceResult` | yes | Takes `contents` and `meta` |
| `ResourceContent` | yes | Takes `content`, `mime_type` and `meta`; both reach the client |
| `SkillsDirectoryProvider(roots, reload, main_file_name, supporting_files)` | yes | Serves the main file, a manifest and, with `supporting_files="resources"`, each other file. See limit 3 |
| `sync_skills` | yes | From `fastmcp.utilities.skills`; writes every skill folder byte for byte. See limit 3 |

### Transforms and visibility

| API | 4.1.1 | What was seen |
|---|---|---|
| `Visibility` | yes | Hides or shows by name, key, version, tag or kind |
| `Namespace` | yes | Tools and prompts get the prefix and an underscore; URIs get it as their first segment |
| `ResourcesAsTools` | yes | Adds `list_resources` and `read_resource` |
| `PromptsAsTools` | yes | Adds `list_prompts` and `get_prompt` |
| `BM25SearchTransform` | yes | From `fastmcp.server.transforms.search`; replaces the list with `search_tools`, `call_tool` and the names in `always_visible` |
| `mcp.enable` | yes | Takes the same filters and `only`, which hides everything else |
| `mcp.disable` | yes | Takes the filters, without `only` |
| `ctx.enable_components` | yes | Changes one session's view, see limit 2 |
| `ctx.disable_components` | yes | Changes one session's view, see limit 2 |
| `ctx.reset_visibility` | yes | Drops the session's changes, see limit 2 |

### Context, headers and requests to the client

| API | 4.1.1 | What was seen |
|---|---|---|
| `ctx.send_notification` | yes | Takes a server notification object; the client's message handler received it |
| `get_http_headers` | yes | Empty outside a request; leaves `authorization` out unless `include` names it, see limit 4 |
| `InputRequiredResult` | yes | From `mcp.types`, not from `fastmcp.types`. A tool returns it, the client answers and the tool runs again with `ctx.input_responses` |
| `ElicitRequest` | yes | From `mcp.types`; the client's elicitation handler answers it |
| `CreateMessageRequest` | yes | From `mcp.types`; the client's sampling handler answers it |

### Proxy and token verifiers

| API | 4.1.1 | What was seen |
|---|---|---|
| `create_proxy` | yes | From `fastmcp.server`; forwards a call to the server behind it |
| `TokenVerifier` | yes | The base class; `verify_token` returns the access record or nothing |
| `StaticTokenVerifier` | yes | Let the known caller in over HTTP and refused the unknown one |
| `JWTVerifier` | yes | Name, arguments and base class checked; no signed key was verified |
| `DebugTokenVerifier` | yes | Name, arguments and base class checked |
| `IntrospectionTokenVerifier` | yes | From `fastmcp.server.auth.providers.introspection`; name, arguments and base class checked, no endpoint was called |

## Limits

1. `client.initialize_result` is `None` on a 2026-07-28 connection, the default. Use `mode="legacy"`, or read
   `client.server_info`, `client.server_capabilities`, `client.instructions` and `client.protocol_version`, which hold in
   both eras.
2. Visibility per session works on a handshake connection. On a 2026-07-28 connection 4.1.1 accepts
   `ctx.enable_components` and changes nothing, in memory and over HTTP. 4.2.11 applies it in memory and refuses it over
   HTTP when the caller is not authenticated, because such a connection has no session.
3. 4.2.11 marks `SkillsDirectoryProvider` under `fastmcp.server.providers.skills` and `sync_skills` as deprecated and
   says it removes both in 4.3. The replacements it names are `fastmcp.skills.provider.SkillsDirectoryProvider` and
   `client.read_skill`, neither of which 4.1.1 has. The contract test turns red on the release that drops them.
4. `get_http_headers` drops the authorization header by default. Code that needs it passes `include`.
5. `ctx.list_roots` is gone. A tool uses `ctx.session.list_roots()` on a handshake connection, or returns an
   `InputRequiredResult` with a `ListRootsRequest` on a 2026-07-28 one.

Between 4.1.1 and 4.2.11 no argument in the contract changed. `ResourceResult` gained `ttl_ms` and `cache_scope`, and
`SkillsDirectoryProvider` gained `experimental_skills`. FastMCP 3.4.17 lacks `Client(mode=)` and `InputRequiredResult`.

## Memory of the import

Resident memory of a fresh Python process right after the import, median of 7 processes on 4.1.1 and of 3 on 4.2.11. The
spread stayed within 0.4 MiB.

| Import | 4.1.1 | 4.2.11 |
|---|---|---|
| none, Python alone | 8.7 MiB | 8.6 MiB |
| `import fastmcp` | 42.7 MiB | 42.8 MiB |
| `import mcp` | 68.9 MiB | 68.8 MiB |
| `from fastmcp import FastMCP` | 78.7 MiB | 80.4 MiB |
| `from fastmcp import Client` | 82.0 MiB | 83.1 MiB |
| `from fastmcp import FastMCP, Client` | 88.2 MiB | 89.0 MiB |

`import fastmcp` alone loads neither the server nor the client: both names load on first use. Task t10.1 compares a
running server, so its floor is the 78.7 MiB of `from fastmcp import FastMCP`, not the 42.7 MiB of the bare import.
Import times are not reported: the machine ran other work and they varied by a factor of two.

## Lazy front

The plan removed the lazy front and its stored catalog, task t3.3, on 19 October 2026: the server speaks HTTP only. One
server process per machine pays the import once, so no session needs a light front that delays it. The figures above are
what a front per session would have saved.

## Reproduce

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python 'fastmcp==4.1.1'
.venv/bin/python -c 'import fastmcp; print(next(line for line in open("/proc/self/status") if line.startswith("VmRSS")))'
```

CI ran the contract on three releases, two of them on a proof branch that never landed:

| Release | Outcome | Run |
|---|---|---|
| 4.2.11, locked | 66 passed | [52396868226](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52396868226) |
| 4.1.1 | 66 passed | [52397566522](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52397566522) |
| 3.4.17 | 58 contract cases skipped, 8 other cases passed | [52397041833](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/52397041833) |

The last column of the answers is what those tests assert or what a scratch script printed on the same day. The limits on 2026-07-28 connections, the memory figures and the comparison
with 4.2.11 and 3.4.17 come from scratch scripts and no test holds them. This one shows limit 2, `False` on 4.1.1 and
`True` on 4.2.11:

```python
import asyncio

from fastmcp import Client, Context, FastMCP

server = FastMCP("visible")


@server.tool(tags={"hidden"})
def two() -> str:
    return "2"


@server.tool
async def show(ctx: Context) -> None:
    await ctx.enable_components(names={"two"}, components={"tool"})


async def main() -> None:
    async with Client(server) as client:
        await client.call_tool("show")
        print("two" in {tool.name for tool in await client.list_tools()})


server.disable(tags={"hidden"})
asyncio.run(main())
```

CI runs the contract on the locked release:

```bash
gh workflow run proofs.yml --ref BRANCH -f proof=tests -f tests=tests/test_fastmcp_api_contract.py
```
