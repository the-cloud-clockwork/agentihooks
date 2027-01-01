# FastMCP Manifesto

## 0. Scope and protocol eras

All roles. Verify FastMCP and SDK pins and negotiated capabilities. Legacy sessions have back channels; sessionless requests do not. Keep section 6 unassigned.

## 1. Composition root

One server; `on_duplicate="error"`; version from the package via `importlib.metadata.version`. Instructions ≤2,000 characters; first 512 self-contained. Run transports at the entry point; authenticate remote HTTP.

## 2. Components

Use async tools, typed described arguments, `Depends`, accurate annotations and `_meta`. Resources declare MIME types; templates use `{path*}` and `{?q}`. Reject traversal, absolute paths and symlink escape. Prompts return typed messages; completions and templates share resource/tool identity and visibility. Bound results and test refusals.

## 3. Providers and transforms

`Provider` lists match lookups. Use `SkillsDirectoryProvider`, `Namespace`, `Visibility`. `ResourcesAsTools`/`PromptsAsTools` share authorized records. Search narrows discovery, not access. References: agentihooks, agentibrain-kernel `services/mcp`.

## 4. Identity

Stdio uses its owner's launch environment; HTTP uses verified request headers. Never trust inherited environment as identity on a shared daemon. Refuse missing identity and cross-caller access; redact secrets.

## 5. Visibility by tag and the version policy

Tags govern lists and direct access alike. Test hidden-name refusal and supported versions. Deprecate before removal; upgrade pinned SDK, FastMCP and callers together.

## 7. Notifications and reload

Emit list_changed only inside a capable request. Use `watchfiles` in dev and daemon; swap snapshots atomically, retain valid state on failure and notify pending changes on the next request.

## 8. Elicitation guard pattern and the Elicitation hook

Require negotiated capability, legacy request and attendance before the `Elicitation` hook. Validate accepted answers before effects; preserve decline and cancel. Unattended clients decline; absent support refuses or takes explicit arguments.

## 9. Sampling

Server-side sampling is off by default; configure the key by environment variable name, never its value. Bound cost, timeout and output; refuse a missing key. Borrow the caller's model only with consent and legacy sampling capability through `CreateMessageRequest`.

## 10. Middleware, logging, progress, pagination, caching and error masking

Middleware preserves identity and cancellation. Redact logs; progress needs an active request/token. Bound pagination with stable cursors. Cache by caller, visibility, arguments and version with TTL/reload invalidation. Mask unexpected errors; test isolation and refusal.

## 11. Lazy discovery front and the topology decision rule

Search, fetch the contract, then call one record. Extend the owned root; namespace in-process modules. Proxy only across ownership or lifecycle boundaries; shared authenticated daemon for many sessions, stdio for a dedicated child.

## 12. Testing

Use in-memory `Client`, `mode="legacy"` for legacy capabilities, and default negotiation. Catalog tests cover schemas, annotations, results, hidden access, traversal, reload and refusal. Run **fastmcp inspect** and gate **fastmcp_lint**; prove planted violations in CI.

## 13. Connectors

Implement `hooks.connectors.contract` `Connector`; discover `agentihooks.connectors` entry points. Profiles bound delivery; packages own private settings. Mount by namespace, caller visibility. Isolate host calls; elicit if attended. Second reference: agentibrain-kernel.

## 14. External references

Fetch on demand against the pins; never paste manuals.

| Subject | URL |
|---|---|
| Server | https://gofastmcp.com/servers/server |
| Components | https://gofastmcp.com/servers/tools |
| Providers | https://gofastmcp.com/servers/providers/overview |
| Sampling | https://gofastmcp.com/servers/sampling |
| SDK migration | https://py.sdk.modelcontextprotocol.io/migration/ |
| Claude Code MCP | https://code.claude.com/docs/en/mcp |
| Codex MCP | https://developers.openai.com/codex/mcp/ |

## 15. Enforcement mapping

Lint diagnostics name their section; each rule needs a red fixture.

| Lint rule | Sections |
|---|---|
| `fastmcp-composition` | 1 |
| `fastmcp-instructions-budget` | 1, 11 |
| `fastmcp-components` | 2 |
| `fastmcp-provider-visibility` | 3, 5 |
| `fastmcp-request-identity` | 4 |
| `fastmcp-request-notifications` | 7 |
| `fastmcp-elicitation-guard` | 8 |
| `fastmcp-sampling-opt-in` | 9 |
| `fastmcp-runtime-boundaries` | 10 |
| `fastmcp-client-contract` | 12 |
