### Fixed

- A Codex agent whose `agentihooks seat brief` output is truncated is no longer refused every tool for its whole life when the swarm store is slow. The command saves the brief it printed for its session, and the first read hook uses that file instead of reading the store again inside its ten second limit.
