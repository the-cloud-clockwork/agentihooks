### Fixed

- A bus state store's bulk read of more than 256 keys under one prefix reads them through one wildcard consumer, and smaller reads split their named filters over consumers that each fit the NATS payload limit, so listing the 50,890 swarm names no longer fails with PayloadTooLarge or a consumer create timeout.
