### Added

- Members get an account of their own: a login whose credential names the JetStream API's prefix in a tag does a hive's whole work without making a consumer or a stream.
- `agentihooks hive end-logins <member> --until <unixtime>` ends a member's earlier bus logins without retiring it.
- Members and services can have NATS accounts of their own: `agentihooks hive nats-trust` reads them from the users file, `agentihooks hive push-accounts` hands them to the running servers, and `agentihooks hive move <member>` signs a member into the members' account, `--back` into the swarm account again. Without such a list nothing changes.

### Changed

- An account update waits for every NATS server. `hive revoke` succeeded on the answer of one; now it fails and names the
  servers that did not confirm, and running it again finishes the work.

### Fixed

- With the swarm's keys in NATS, a large read no longer fails after five seconds when a record it waits for ends its life meanwhile.
- With the swarm's keys in NATS, a read of many keys that fails no longer goes on asking for the rest of them.
