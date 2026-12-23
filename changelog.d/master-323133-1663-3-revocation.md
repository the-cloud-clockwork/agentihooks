### Added

- `python -m scripts.inbox.live_processes` lists the release and the Redis connections of every agentihooks process of a host, and with `--older-than` only those that stand in the way of a move of the records.

### Fixed

- `agentihooks hive revoke` no longer reports a hive's Redis user as revoked when no Redis answered: it names the user, keeps it on record in NATS and the hive endpoint drops it once Redis answers. A Redis that refuses the login or is loading or full fails the command instead of counting as gone, and a move of the records back to Redis drops the users of hives that are no longer in the index.
- A process of a hive counts as that hive's member while the records are in NATS, whatever Redis URL its timers and hooks set.
