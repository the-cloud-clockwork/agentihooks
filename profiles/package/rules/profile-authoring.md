---
description: Creating, changing, importing or reviewing profiles and agentihub packages requires their OTEL agent class
paths: ["**/profile.yml", "**/command.yml"]
---
# Profile authoring

Every profile declares its own mandatory `otel.agent_class` in `profile.yml`,
even when extending another. Agentihub packages declare it in `command.yml`:

```yaml
otel:
  agent_class: engineer
```

Use lowercase words joined by dashes; `unclassified` is reserved. A manifest
with `kind: overlay` declares none. Preserve the pair when changing or importing
profiles and require it in reviews. Check the checkout before shipping with
`agentihooks profile classes CHECKOUT`.

Swarm agents take their profile's class; master and slave seats take their seat
name. Missing classes become `unclassified` and never refuse a start; only the
class check rejects a profile without one.
