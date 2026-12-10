### Added

- `agentihooks claude --route claude-ai --slot N` launches a live claude ai session on stored master login slot N only, whatever quota that login has left.

### Changed

- `--route` is a force: `agentihooks claude --route claude-ai` launches even when every stored login is spent, trying spent logins last and saying so on stderr, and an operator's `--route <account>` outside any swarm or hive is no longer refused by the master slot gate. Swarm and hive workers keep the gate.
