# Known Issues

## Broadcast delivery inconsistency across sessions

**Status:** Closed on 2026-12-28
**Date:** 2026-04-07
**Severity:** Medium

Some Claude Code sessions received broadcast messages and others did not, while hooks injected broadcast text from a
shared file.

That delivery is gone. A broadcast is one inbox message to every live session of the host, found in the session list,
and `agentihooks broadcast` prints whom it reached and whom it did not. A session that got nothing is absent from
`agentihooks status`, does not listen to the channel named in its `AGENTIHOOKS_BASE_CHANNELS`, or runs on another host.
