### Fixed

- A test run started from an agent session no longer writes its ledgers into the shared ledger: the addresses of its
  database and its servers are dropped before collection in every worker, and a test that connects to a database on
  another machine fails.
- A swarm session, a master included, is refused a new ledger or swarm while `LEDGER_DIR` names a scratch folder and
  `AGENTIHOOKS_SWARM_DATABASE_URL` still names the shared database.
