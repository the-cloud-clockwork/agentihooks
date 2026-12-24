---
name: fastmcp-build
description: Builds, extends, migrates and tests MCP servers and clients on FastMCP 4 and MCP SDK 2, from checking a call against the installed release to a server template, caller identity over HTTP and in memory tests. Use when adding or changing an MCP tool, resource, prompt or server, when connecting to one with a Python client, when moving code off the SDK's old FastMCP module or FastMCP 3, or when the user says "MCP server", "FastMCP" or "add an MCP tool".
---

# FastMCP Build

FastMCP changed most of its surface between major versions, so what you
remember of it is a lead, never a fact. The installed release is the authority.

## Steps

1. **Read the installed release.** Print both versions, then the signature of
   each call you plan to use:

   ```bash
   python -c "from importlib.metadata import version as v; print(v('fastmcp'), v('mcp'))"
   python -c "import inspect, fastmcp; print(inspect.signature(fastmcp.FastMCP.tool))"
   ```

   Use the interpreter the server runs on. FastMCP 3 or SDK 1 installed →
   read [references/migration.md](references/migration.md) first. Done when
   every call you plan to write was printed by that interpreter.

2. **Choose the place.** The repository already runs a server → add a module
   to its composition root and match its neighbours. None → copy
   [templates/server.py](templates/server.py). A server you do not own →
   mount or proxy it, [references/components.md](references/components.md).
   Done when you can name the one function that builds the server.

3. **Write the failing test.** Call the new component through a client and
   assert its result and one refusal:
   [references/testing.md](references/testing.md). Done when the test fails
   because the component does not exist.

4. **Write the component.** Tool for an action or query, resource for content
   with an address, prompt for a message the user picks. Type and describe
   each argument, annotate each tool, raise `ToolError` with the next step for
   an expected failure. Signatures and result types:
   [references/components.md](references/components.md). Done when the test of
   step 3 passes.

5. **Settle who is calling.** The component reads or changes something that
   belongs to one caller → read
   [references/identity.md](references/identity.md) and add the test with two
   callers. Otherwise say in the change that every caller gets the same answer.
   Done when no code path reads the caller from the server's own environment.

6. **Prove the process.** Start the server the way its supervisor does and
   call the component once over HTTP. Done when that call returned the
   expected result from the running process.

## Checks before it lands

```
- [ ] every imported name and keyword was printed by the installed release
- [ ] result is bounded, and a cut result says so
- [ ] a tool argument used as a path is resolved and kept inside its folder
- [ ] one test per refusal, and one with two callers where identity matters
- [ ] renamed or removed tool: every caller changed in the same landing
- [ ] both packages pinned below their next major version
```
