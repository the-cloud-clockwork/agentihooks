# Who is calling

Contents: reading the caller, what each source proves, tokens, state between calls, asking the user.

One process serves every session, so its environment names the shell that
started it. The caller is in the request.

## Reading the caller

```python
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from mcp.types import ToolAnnotations

mcp = FastMCP("notes")


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def my_notes() -> list[str]:
    """List the notes of the calling session."""
    caller = get_http_headers().get("x-notes-caller", "")
    if not caller or caller.startswith("${"):
        raise ToolError("the request names no caller: send the x-notes-caller header")
    return [f"note of {caller}"]
```

- Names arrive in lower case. Outside a request the result is empty, which the refusal above covers.
- `authorization`, `cookie` and `mcp-session-id` are left out. `get_http_headers(include={"mcp-session-id"})` adds one.
- A harness that does not expand variables in a header sends the reference itself, `${NAME}`. Treat it as missing.
- `fastmcp.server.dependencies.get_http_request` returns the whole request and raises `RuntimeError` outside one.

## What each source proves

| Source | Proves | Good for |
|---|---|---|
| Argument | nothing | naming a target the caller may read anyway |
| Header | nothing, any local process can send it | choosing which content to show |
| Verified token | the holder has the token | authorizing a change |
| Process at the other end of a loopback connection | which program is calling | authorizing a change on one machine |

## Tokens

```python
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import JWTVerifier, require_scopes
from fastmcp.server.dependencies import get_access_token
from mcp.types import ToolAnnotations
from pydantic import Field

verifier = JWTVerifier(jwks_uri="https://issuer.example/keys", issuer="https://issuer.example", audience="notes")
mcp = FastMCP("notes", auth=verifier)
NOTES = {("client-1", "first"): "# First"}


@mcp.tool(auth=require_scopes("notes:write"), annotations=ToolAnnotations(destructive_hint=True))
def delete_note(name: Annotated[str, Field(description="Name of the note")]) -> str:
    """Delete one note of the token's owner."""
    token = get_access_token()
    if token is None or NOTES.pop((token.client_id, name), None) is None:
        raise ToolError(f"no note {name} of this caller")
    return f"{name} deleted"
```

- `auth` on a component hides it from a caller without the scope and refuses the call.
- In a test, `fastmcp.server.auth.StaticTokenVerifier` accepts tokens you list. It never runs in production.

## State between calls

- The newest protocol revision opens no session, and `stateless_http=True` opens none on any revision. `ctx.set_state` then lasts
  for one request.
- Keep state in a store under the verified caller. `fastmcp.server.sessions.UserSession` as a parameter type gives a
  bucket per token owner; it needs `auth`.
- `fastmcp.server.sessions.SessionProvider` adds tools that mint a session id the model passes back. With no `auth`
  that id is all a stranger needs.

## Asking the user

`ctx.elicit` works only for a client on an older revision that has a user. On the newest one it raises. Take the answer
as a required argument, and let the tool refuse with the question in its `ToolError` when it is missing.
