### Added

- Every profile declares the class of its agent as `otel.agent_class` in `profile.yml`, an agent package in `command.yml`, and `agentihooks profile classes` lists them and fails on one that does not. `hooks.context.agent_class.of_agent` gives the class of a swarm agent from its lane and profile, `of_session` the class of a session. An agent without one is `unclassified` and starts as before. All shipped profiles declare theirs.
- `agentihooks.agent.running` reports every running agent process under its class, 1 while it runs, idle or not, and 0 once it ended. The hive daemon sends it from a thread of its own; on a machine without one the hooks start a detached helper. A reader drops an agent it has not heard from for five minutes.

### Fixed

- A gauge is exported only when it was recorded since the last export. The SDK repeated the last value of every gauge for as long as a hive daemon lived, so ended sessions stayed in `agentihooks.presence.agent` and the token gauges for hours, and after 2000 sessions a daemon reported no new one.
- The sender of the running agents never reports an agent as ended because the session list could not be read, starts again after it failed to open its lock, hands that lock to the helper it starts so there is only ever one, starts a helper at most once a minute, and never raises into a hook.
