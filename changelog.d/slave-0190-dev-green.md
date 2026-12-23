### Fixed

- A hive no longer reads the transport record of every Codex launch that ever ran on each lane poll. It reads the records of the launches that still hold an endpoint, which ends about 1,000 NATS messages a second per hive.
