### Fixed

- A process that sets `LEDGER_DIR` to its own folder with `AGENTIHOOKS_SWARM_DATABASE_URL` removed keeps its ledgers in
  that folder: the files under `~/.agentihooks` no longer put the shared database's address back.
