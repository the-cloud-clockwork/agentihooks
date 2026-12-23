### Fixed

- The unlink of an orphan scheduler wake key sits with the record steps, under a Semgrep rule of its own that accepts it only as one step that checks the list type and the missing end and deletes. The rule on the scheduler files is unchanged and finds nothing there.
- A message sent while NATS does not answer waits in the local outbox and arrives once, also when the name lookup is what timed out, and a long outage no longer sets it aside. The reply tool of the inbox channel queues its answer the same way.
