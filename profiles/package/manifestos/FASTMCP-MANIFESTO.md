# FastMCP Manifesto — MCP Servers and Clients

## 0. Scope and protocol eras

Applies to every role building, changing or consuming an MCP server. Read the relevant numbered section before its first change; the fastmcp-build skill supplies scaffolds and the proof sequence.

- FastMCP and the MCP SDK are separate packages. Verify imports, signatures and capabilities against the installed pinned release. Upgrade both packages and callers together, below their next major versions.
- Distinguish the legacy session protocol from the newest sessionless protocol. Legacy sampling, elicitation and request notifications require the negotiated capability and a live request back channel. Use `mode="legacy"` in their tests. A version string alone proves no capability.
- Use `fastmcp.FastMCP` for owned components; the SDK supplies protocol types and the low level forwarding boundary. Section 6 is intentionally unassigned to keep citations stable.

## 1. Composition root

- One composition root returns one server; a separate entry point runs it. Register categories on that root. One supervised shared daemon serves many sessions; never copy a tool into a second server or start a daemon per session.
- Set `on_duplicate="error"`. Advertise the version from the installed package through `importlib.metadata.version`, never a second version constant.
- Instructions are at most 2,000 characters, with a self-contained first 512 that identify purpose, caller contract and discovery entry point. Tool descriptions start with one useful sentence; long guidance has an address.
- Transport, host, port, path and stateless HTTP settings belong to `FastMCP.run`, not the constructor. Bind loopback; a remote listener requires authentication and explicit allowed hosts. Use stateless HTTP unless a documented capability needs a session. The existing supervisor owns lifecycle and health checks.

## 2. Components

- Tool = action or argument-bearing query; resource = addressed content; prompt = a message the user selects. Names, argument schemas and required result fields are a catalog contract. Ship breaking changes with all callers.
- Prefer async tools and await I/O; move blocking work to a thread. Type and describe every public argument. Use `Depends` from `fastmcp.dependencies` to inject stores and request dependencies rather than exposing them as model arguments.
- Every tool carries `mcp.types.ToolAnnotations`, with accurate read-only and destructive hints; hints authorize nothing. Put presentation and application metadata in `_meta`, separate from public result schemas. Bound responses and mark truncation.
- Resource templates use `{path*}` for path segments and `{?q}` for optional query expansion. Declare MIME types explicitly. Keep resource security enabled; reject traversal, absolute paths and null bytes, resolve symlinks, and keep every target beneath its allowed root. Tool path arguments require the same check explicitly.
- Prompts return typed messages. Completions propose valid prompt and resource-template arguments under the same identity and visibility policy. Keep reusable templates separate from live data and prove their expansions through a client.
- Expected failures raise a typed component error naming a useful next step. Unexpected exceptions are masked at the boundary and logged privately.

## 3. Providers and transforms

- A custom `Provider` adapts an existing catalog or store through async listing and lookup methods that agree. Keep transport outside it. Use `SkillsDirectoryProvider` for skill directories instead of rebuilding its discovery and reload.
- Compose providers and mounted servers with `Namespace` to keep names unique. `Visibility` applies tag, name and version policy to discovery and execution together. A hidden item must also refuse direct lookup and invocation.
- Resource-limited clients get `ResourcesAsTools`; prompt-limited clients get `PromptsAsTools`. Both transforms expose the existing record and preserve authorization rather than copying content.
- `BM25SearchTransform` and `RegexSearchTransform` reduce discovery catalogs; search is never authorization. Test ranked results, exact lookup and hidden component refusal.

## 4. Identity

- A dedicated stdio child may receive its sole owner's identity through launch environment. A shared HTTP daemon reads verified identity from the authenticated request and headers. Never trust inherited environment as the caller of a shared daemon; drop session identity at daemon startup.
- Headers are claims, not permission. A header may select a read view; verify a token through authentication or a trusted transport identity before writes. Missing or unexpanded identity is refused, never replaced with another caller.
- Ordinary header discovery excludes credentials. Never log, return or forward secrets. Sessionless state belongs in a store keyed by verified caller, not a module global or connection. Test concurrent callers and cross-caller refusals.

## 5. Visibility by tag and the version policy

- Define one tag policy for lists, direct reads, calls, prompts and completions. A guessed hidden name is refused. Server-wide enable and disable operations do not replace request authorization.
- Assign component versions deliberately and specify each client's supported versions. Deprecation precedes removal. Catalog tests cover tag combinations, supported and absent versions. Pin FastMCP and the SDK together and compare inventories during upgrades.

## 7. Notifications and reload

- Emit **list_changed** only inside an active request with the negotiated notification capability. An out-of-request watcher updates shared catalog state and records a pending invalidation; the next eligible request sends it. Never fabricate a request context or notify historical sessions.
- Use `watchfiles` in development and the daemon. Debounce edits, build a complete replacement snapshot and swap atomically. Keep the last valid snapshot on parse failure. Notify only affected catalog categories and changed resource contents. Test additions, removals, failed reload and requestless changes.

## 8. Elicitation guard pattern and the Elicitation hook

- Before asking, check negotiated elicitation support, legacy request context and an attended client. The newest sessionless protocol cannot elicit. Without that contract, take the answer as a tool argument or return a typed refusal naming the missing prerequisite.
- Accept, decline and cancel are distinct outcomes. Validate accepted content against the declared schema before side effects. An unattended client installs a handler declining every question; it never silently accepts a default.
- Route eligible questions through the `Elicitation` lifecycle hook so harness policy can approve, decline or cancel them. Preserve request identity and schema, expose no secrets and grant no capability the protocol lacks. Test the guard and each outcome, including a refused hook result.

## 9. Sampling

- Server-side model use is an explicit application integration, off by default. Configuration names the environment variable holding the key and an enable flag; secret values never appear in instructions, schemas, logs or source. Bound model, cost, timeout and output. A missing key yields a typed refusal, never an ambient credential fallback.
- Borrowing the caller's model is a separate legacy-only capability: send a `CreateMessageRequest` over the negotiated request back channel after checking sampling support and client consent. Server credentials prove no such consent. The newest protocol has no back channel; use an explicit application model integration there.
- Prove disabled mode, missing key, declined caller sampling, absent capability and bounded success with fakes. A paid model call is a separately authorized integration proof.

## 10. Middleware, logging, progress, pagination, caching and error masking

- Middleware covers relevant list, get and call paths consistently; preserve cancellation, authentication and context while awaiting the next handler. Scope rate and response limits by verified caller when the budget belongs to one caller.
- Log operation, duration and safe correlation identifiers with sensitive arguments redacted. Send bounded, monotonic progress only through an active request and negotiated progress token.
- Listings have stable pagination, bounded page sizes, last-page and invalid-cursor proofs. Cache keys include caller, visibility, arguments and component version; choose an explicit TTL and invalidate on reload. Never share private data through an unscoped cache.
- Set `mask_error_details=True`. Expected errors name a next step; unexpected details stay in private logs. Test masking, truncation notices, cancellation, cache isolation and pagination through clients.

## 11. Lazy discovery front and the topology decision rule

- A large catalog starts with a small discovery front: search, fetch the selected contract, then call. Tools and resources read one underlying record. Keep always-visible instructions within section 1's budget and prove discovered components can be invoked.
- Add owned functionality to the existing root. Mount an in-process provider behind a namespace for modular ownership. Proxy an external server only when lifecycle, security or deployment ownership requires a separate process. Use a shared authenticated daemon for many sessions and stdio for a host requiring a dedicated child. Record the constraint deciding topology.

## 12. Testing

- An in-memory `Client` over the composition root proves catalog names, schemas, annotations, results and refusals. Use `mode="legacy"` for legacy capability tests and separately cover default negotiation and its refusals. Direct decorated-function calls skip the contract.
- Freeze supported catalogs and cover tags, versions, completions, resources, prompts, traversal and symlink escape, two concurrent callers, hidden direct access, reload, elicitation, sampling disabled mode, middleware masking, limits and pagination. HTTP-only behavior uses an in-process ASGI client; the supervised entry point also gets one real-process call.
- Run `fastmcp inspect` against the root and compare its catalog to the fixture. Add **fastmcp_lint** to the project's gates using section 15's mapping; inspection alone enforces no rule. Tests run in the project's authorized CI environment.

## 13. Connectors

- One connector per package uses the connector contract; the profile owns enablement, cadence and size limits, the package owns implementation. The scaffold keeps identity request-scoped and declines unattended elicitation. Detailed connector policy is filled by t6.5; its integration proof remains with that task.

## 14. External references

Fetch only the page the next decision needs, verify it against the pinned release and cite the URL. The table is a lookup index; never paste fetched manuals into doctrine.

| Subject | URL |
|---|---|
| Composition root | https://gofastmcp.com/servers/server |
| Tools and dependencies | https://gofastmcp.com/servers/tools |
| Resources and templates | https://gofastmcp.com/servers/resources |
| Prompts and completions | https://gofastmcp.com/servers/prompts |
| Providers | https://gofastmcp.com/servers/providers/overview |
| Transforms and visibility | https://gofastmcp.com/docs/servers/transforms/transforms.md |
| Authentication | https://gofastmcp.com/docs/servers/auth/authentication.md |
| Context and notifications | https://gofastmcp.com/servers/context |
| Elicitation | https://gofastmcp.com/servers/elicitation |
| Sampling | https://gofastmcp.com/servers/sampling |
| Middleware | https://gofastmcp.com/servers/middleware |
| Client testing | https://gofastmcp.com/clients/client |
| SDK migration guide | https://py.sdk.modelcontextprotocol.io/migration/ |
| Claude Code MCP | https://code.claude.com/docs/en/mcp |
| Codex MCP | https://developers.openai.com/codex/mcp/ |

## 15. Enforcement mapping

The project's **fastmcp_lint** gate implements this rule contract. Link diagnostics to these sections and prove a planted violation turns each rule red before claiming enforcement.

| Lint rule | Sections | Required finding |
|---|---|---|
| `fastmcp-composition` | 1 | Multiple roots, permissive duplicates or hardcoded version |
| `fastmcp-instructions-budget` | 1, 11 | Instructions over 2,000 characters or a first 512 requiring missing context |
| `fastmcp-components` | 2 | Untyped or undescribed arguments, missing annotations or MIME type, unsafe paths |
| `fastmcp-provider-visibility` | 3, 5 | Lists and direct access disagree on tags or versions |
| `fastmcp-request-identity` | 4 | Shared daemon identity comes from inherited environment |
| `fastmcp-request-notifications` | 7 | Request notification without request capability |
| `fastmcp-elicitation-guard` | 8 | Question without capability, attendance or outcome validation |
| `fastmcp-sampling-opt-in` | 9 | Implicit sampling or embedded secret |
| `fastmcp-runtime-boundaries` | 10 | Unmasked errors, unbounded pages or caller-unscoped private caching |
| `fastmcp-client-contract` | 12 | Catalog and refusal proofs call functions directly |
