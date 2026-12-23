### Changed

- `agentihooks hive scope` and `agentihooks hive nats-trust` work without a Redis once the swarm's keys are in NATS: with `AGENTIHOOKS_SWARM_STORE=records` they sign themselves a NATS login with the hub signer that `AGENTIHOOKS_NATS_SIGNER` and `AGENTIHOOKS_NATS_TRUSTED_OPERATOR` name.
