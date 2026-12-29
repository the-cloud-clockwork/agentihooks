---
name: fastmcp-build
description: Builds, extends, migrates and tests MCP servers and clients with the pinned FastMCP and MCP SDK releases. Use for an MCP tool, resource, prompt, provider, connector or server, a Python MCP client, or migration from the SDK server module. Reads the relevant numbered doctrine, scaffolds a single composition root and proves catalog, identity and refusal contracts through clients.
---

# FastMCP Build

1. **Read the contract and installed release.** Read `doctrine://fastmcp/1` with
   the resource reader or its doctrine reader tool equivalent. Read other numbered
   sections only for the component being changed. Print the installed FastMCP
   and MCP versions and every signature you will use with the server interpreter.
   Older releases require [references/migration.md](references/migration.md).
   Done when the root contract and every planned call are verified.

2. **Choose and scaffold the root.** Extend the root already running. A new
   server starts from [references/composition_root.py](references/composition_root.py)
   or the fuller [templates/server.py](templates/server.py). A custom catalog
   starts from [references/provider.py](references/provider.py); an external
   connection starts from [references/connector.py](references/connector.py).
   Component choices and middleware are in
   [references/components.md](references/components.md). Done when one function
   builds the server with duplicate rejection and its installed package version.

3. **Add the failing contract test.** Through an in-memory Client, assert the
   catalog, public schema, annotations, one result and one refusal. Use
   `mode="legacy"` only for legacy capability tests, with separate default
   negotiation coverage. [references/testing.md](references/testing.md) covers
   clients and ASGI-only behavior. Run tests in the project's authorized CI.
   Done when the new contract fails because the behavior is absent.

4. **Build the component and caller boundary.** Type and describe arguments,
   annotate tools, declare resource MIME types and secure path inputs. Set
   metadata apart from public result schemas. Components with caller-owned data
   also use [references/identity.md](references/identity.md) and a concurrent
   two-caller refusal test. Shared daemons obtain identity from requests;
   dedicated stdio children may inherit their single owner's launch identity.
   Done when the contract test passes and hidden direct access is refused.

5. **Inspect and enforce.** Run `fastmcp inspect --help`, then `fastmcp inspect`
   against the actual composition root using the installed CLI's export options.
   Compare the catalog with the contract fixture. Add **fastmcp_lint** to the
   project's gates using `doctrine://fastmcp/15`; prove a planted violation turns
   each applicable check red. If the project has no lint implementation, build
   that gate before claiming enforcement. Done when inspection agrees and the
   lint gate runs automatically in CI.

6. **Prove the process.** Start it through its existing supervisor and make one
   real-process call over the chosen transport. Exercise legacy-only elicitation
   and sampling only with negotiated capability, consent and an attended client;
   an unattended connector declines. Server-side sampling stays off unless
   explicitly configured by environment variable name. Done when the process
   call succeeds and every changed contract and refusal proof is green.

Keep instructions within 2,000 characters with a self-contained first 512.
Bound responses and mark truncation. Pin both packages below their next majors;
ship renamed or removed components with all callers in one change.
