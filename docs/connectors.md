---
title: Connectors
parent: Hook System
nav_order: 9
---
# Connectors

{: .warning }
The `agentihooks connector` CLI has been removed. Connector functionality is now handled through the **bundle system** and **profile-level settings overrides**. See [Bundles](bundles.md) for the current approach.

A [context connector](reference/connectors.md) is something else: the part of a package that gives a session its context.

## Migration

`agentihooks init` takes every old connector entry out of the install record (`~/.agentihooks/state.json`), applies nothing
of it and names it with its folder in a warning. The folder itself stays as it is. Codex and Copilot keep values an earlier
init wrote into their own config from such an entry until you remove them there.

If you were using standalone connectors, migrate their configurations into your bundle:

- **Permission deny rules** -- move into profile `.claude/settings.overrides.json` under the `permissions.deny` key
- **Environment variables** -- move into `~/.agentihooks/.env` or profile-level env overrides
- **Per-profile variations** -- create separate profiles in your bundle with different `settings.overrides.json` files

## How permissions work now

Each profile created or changed during migration needs its own mandatory
`otel.agent_class` in `profile.yml`:

```yaml
otel:
  agent_class: engineer
```

Use lowercase words joined by dashes. Agentihub packages put it in `command.yml`;
`kind: overlay` declares none. Preserve it in imports and reviews, then run
`agentihooks profile classes CHECKOUT`.

Permission deny rules are configured in the profile's `.claude/settings.overrides.json`:

```json
{
  "permissions": {
    "deny": [
      "mcp__gateway-prod__mediagen-*",
      "mcp__gateway-prod__paper2slides-*"
    ]
  }
}
```

These are merged during `agentihooks init` on top of the base settings.

## Bundle-based approach

Instead of linking individual connectors, put all your customizations in a bundle:

```
my-tools/
├── .claude/
│   ├── .mcp.json              # Bundle MCP servers
│   ├── skills/
│   ├── agents/
│   ├── commands/
│   └── rules/
└── profiles/
    ├── default/
    │   ├── CLAUDE.md
    │   ├── profile.yml
    │   └── .claude/
    │       └── settings.overrides.json   # deny rules for default profile
    └── coding/
        ├── CLAUDE.md
        ├── profile.yml
        └── .claude/
            └── settings.overrides.json   # deny rules for coding profile
```

Install with:

```bash
agentihooks init --bundle ~/dev/my-tools --profile default
```

See [Bundles](bundles.md) for full documentation.
