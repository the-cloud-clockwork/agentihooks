### Fixed

- `agentihooks hive revoke` no longer reports a hive's Redis user as revoked when no Redis answered: it names the user, keeps it on record in NATS and the hive endpoint drops it once Redis answers. A Redis that refuses the login or is loading or full fails the command instead of counting as gone, and a move of the records back to Redis drops the users of hives that are no longer in the index.
- A process of a hive counts as that hive's member while the records are in NATS, whatever Redis URL its timers and hooks set.
