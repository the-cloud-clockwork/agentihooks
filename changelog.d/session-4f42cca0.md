### Fixed

- A CI lab worker deleted while it starts up no longer leases for the whole 2100 second grace: it runs under tini instead of as PID 1, which dropped a SIGTERM that arrived before its handler, and main installs that handler before anything else.
- A CI lab unit whose commit the remote no longer serves ends as `unserved` at its first fetch failure instead of crashing to reap and being leased again.
- A CI lab unit whose commit the remote does not serve fails its gate closed instead of leaving it neutral, so a required check on a head GitHub still wants never passes without its tests; only a unit on a head no ref reaches is retired, and a head still wanted stays retryable.
