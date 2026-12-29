### Added

- `agentihooks link-profile link PATH --solo` gives a profile to the agents of one repo or agent folder, for Claude Code and Codex, and leaves the global install alone. `.agentihooks/config.yaml` of the folder keeps it, `unlink --solo` takes it back, and `agentihooks init --here` applies every such config in and below the current folder.
