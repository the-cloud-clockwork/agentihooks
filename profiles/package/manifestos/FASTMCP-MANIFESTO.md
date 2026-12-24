---
roles: [engineer]
---

# FastMCP Manifesto — MCP Servers and Clients

What every MCP server and client here must hold. The `fastmcp-build` skill is how to build one. Every name below exists in FastMCP 4 on MCP SDK 2; a test imports each.

## 1. One Server, Served Over HTTP

- One process per machine serves every session. Never one server per session, never a copy of a tool in a second server.
- `fastmcp.FastMCP` is the server class. The protocol package `mcp` supplies types only (`mcp.types`); its low level server is for a router that forwards calls it does not own.
- One composition root builds the server from categories and returns it; a second function runs it. Tests and tools call the first and never open a port.
- `FastMCP.run` takes transport, host, port, path and `stateless_http`. The constructor refuses them.
- Bind loopback. Another host only with `auth` set and `allowed_hosts` named: the Host and Origin check is on by itself for loopback only.
- `stateless_http=True` unless a tool needs a session: a restart then costs no client its connection.
- The existing supervisor starts, restarts and health checks the process. No second daemon.

## 2. Components

- Tool = an action or a query with arguments. Resource = content with an address. Prompt = a message the user picks. Long text is a resource, never a tool description.
- A tool name, its arguments and its result shape are a contract: a rename or a removed field ships with every caller in the same landing.
- Every argument is typed and described. Every tool sets `mcp.types.ToolAnnotations`: `read_only_hint` for a read, `destructive_hint` for a write that loses data. A hint informs the client and guards nothing.
- Expected failure → raise `fastmcp.exceptions.ToolError` naming the next step. `mask_error_details=True`, so any other exception reaches the caller as a bare failure and the log as itself.
- Bound every answer: `list_page_size` for listings, `fastmcp.server.middleware.response_limiting.ResponseLimitingMiddleware` for results. A cut answer says it was cut.
- A resource template's values are screened by `fastmcp.resources.ResourceSecurity` before the function runs. A tool argument is not: resolve it and refuse one that leaves its folder.

## 3. Caller Identity and State

- The server's environment names the shell that started it. Never read the caller from it; the process drops those variables at start.
- The caller arrives with the request: an argument, or a header read through `fastmcp.server.dependencies.get_http_headers`. No identity → refuse, naming the missing one. Never answer as somebody else.
- A header is a claim any local process can make. It may choose what a read shows. It never authorizes a write: check a token through `auth`, or the process at the other end of the connection.
- `get_http_headers` leaves out credentials. Never log, return or forward one.
- The newest protocol revision has no session. State between calls lives in a store keyed by the verified caller, never in a module variable or a connection.
- A server cannot ask the user a question on that revision: `Context.elicit` raises there. Take the answer as an argument. A client with no user at it declines every question.

## 4. Disclosure

- Always visible text is small: server instructions at most 2,000 characters whose first paragraph, at most 512, stands alone; one sentence per tool first.
- Everything else is reached on demand by id, through a resource and through a tool that reads the same record, because some harnesses cannot browse resources.
- Hide by role or caller with one rule that covers list, read, call and prompt alike. A hidden tool that still answers a call is a hole.
- `FastMCP.disable` and `FastMCP.enable` choose what a whole server shows; `FastMCP.mount` with a namespace joins another server without name clashes.
- Content that changes on disk reports it, `FastMCP.notify_resources_changed`, or its result says it may be stale.

## 5. Proof

- `fastmcp.Client` over the server object tests names, schemas, results and refusals, with no port.
- `fastmcp.utilities.tests.asgi_client` tests what only a request carries: headers, Host check, two callers with two answers at the same time.
- One test starts the real process and calls it: that is the only proof of the entry point.
- A frozen inventory of tool names, arguments and required fields turns red on a change nobody meant.
- Pin both packages below their next major version. Before a text or a change names a call, find it in the installed release, never in memory or a page for another version.
