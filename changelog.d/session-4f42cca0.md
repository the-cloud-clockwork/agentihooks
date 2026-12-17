### Fixed

- A CI lab worker deleted while it starts up no longer leases for the whole 2100 second grace: it runs under tini instead of as PID 1, which dropped a SIGTERM that arrived before its handler, and main installs that handler before anything else.
- A CI lab unit whose commit the remote no longer serves is retired as `unserved` at its first fetch failure instead of being leased again on every retry or enqueue of its head.
