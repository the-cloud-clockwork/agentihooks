### Fixed

- On the root hive's host a process with no NATS settings, such as a plain terminal, opens the swarm's keys with the saved root login once the records are switched on. Its inbox and its other state stay as they were.
- The controller's quota refresh listener works while the records are switched on: a subscription of the store's client can be opened in a with statement and is closed at its end.
