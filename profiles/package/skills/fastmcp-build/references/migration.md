# Moving to FastMCP 4 and SDK 2

Pin `fastmcp>=4.2.11,<5` and `mcp>=2.4.1,<3` together: FastMCP 4 needs SDK 2, and code on the SDK's old server module
stops importing the moment SDK 2 is installed. Move every user of either package in the same landing.

## Names that are gone

| Gone | Use |
|---|---|
| `mcp.server.fastmcp.FastMCP` | `fastmcp.FastMCP` |
| `mcp.client.streamable_http.streamablehttp_client` | `fastmcp.client.transports.StreamableHttpTransport` |
| `mcp.shared.context.RequestContext` | `mcp.server.context.ServerRequestContext` |
| `FastMCP.settings` | arguments of `FastMCP.run` |
| `FastMCP._tool_manager` | `FastMCP.list_tools`, a coroutine |
| `FastMCP.get_tools` | `FastMCP.list_tools`, a list and no longer a mapping |
| `FastMCP.import_server` | `FastMCP.mount` |
| `FastMCP.as_proxy` | `fastmcp.server.create_proxy` |
| `FastMCP.streamable_http_app` | `FastMCP.http_app` |

## Constructor arguments that moved

The constructor raises on these and names the replacement.

| Refused | Use |
|---|---|
| `host`, `port`, `streamable_http_path`, `stateless_http`, `json_response`, `log_level` | `FastMCP.run` |
| `on_duplicate_tools`, `on_duplicate_resources`, `on_duplicate_prompts` | `on_duplicate` |
| `include_tags`, `exclude_tags` | `FastMCP.enable`, `FastMCP.disable` |
| `tool_serializer` | return `fastmcp.tools.ToolResult` |
| `sampling_handler` | call the model from the tool |

## Behaviour that changed

- Protocol fields are snake case in Python: `is_error`, `input_schema`, `mime_type`. A few old spellings still answer with a
  warning; search for them instead of waiting for one.
- `FastMCP.get_prompt` returns the prompt itself. `FastMCP.render_prompt` renders it.
- `@mcp.tool` gives your function back. Calling it skips the schema, the limits and the middleware, so test through a
  client.
- The HTTP library is `httpx2`. An `httpx` client, timeout or exception class no longer fits.
- The client probes for the newest protocol revision, which has no session and no question to the user.

## Order

1. Store the tool, resource and prompt inventory of the running server as a fixture.
2. Move the pins and every import in one change, tests included.
3. Compare the new inventory with the fixture. Done when names, arguments, required fields and results are the same,
   or each difference is listed in the change.
4. Search the tree for every name in the first column of both tables. Done when none is left.
