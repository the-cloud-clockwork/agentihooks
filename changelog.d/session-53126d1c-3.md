### Fixed

- **pane restore:** a herdr pane whose last command started an agent runs that same command again after a restart, whatever it is (an alias, a shell function, a script, a chained line), on the same conversation and slot; before, a command that was not `claude`, `codex` or `agentihooks` itself was refused.
- **pane restore:** a pane no longer misses its restore when its shell starts more than five seconds after herdr did.
- **herdr resume:** a pane on the claude ai route comes back on its login slot instead of printing that no agent is opened.
