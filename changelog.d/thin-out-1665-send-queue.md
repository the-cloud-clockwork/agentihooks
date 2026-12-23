### Fixed

- A message sent while NATS does not answer waits in the local outbox and arrives once, also when the name lookup is what timed out, and a long outage no longer sets it aside. The reply tool of the inbox channel queues its answer the same way.
