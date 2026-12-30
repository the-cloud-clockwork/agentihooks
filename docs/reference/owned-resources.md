# Owned resource collection

The lifecycle sweep calls `sweep_owned` under its existing lock and shares its process snapshot. `POLICIES` is the canonical resource policy table. It names each resource kind, owner, liveness evidence, confirmation grace and graceful and forced actions.

`record_process` stores independent boot, process and kernel start identities for the launched process and its owner. Missing identity is retained as an uncertain observation. An unknown owner, changed boot or process identity, protected service, live agent or uncertain descendant prevents a signal. Registration never adopts an older process by name.

Server cleanup requires both kernel connection evidence and a fresh server-owned client count. A missing publisher, unreadable descriptor, unknown socket or stale zero count preserves the server. A positive client count protects it until the server updates that count.

The first confirmed owner loss starts a persisted grace clock based on uptime. Every sweep writes its decision and reason. `act=True` alone permits no signal. After independent comparison with the live machine, `approve_audit` records comparison evidence for every audited candidate and binds it to that machine boot, policy and exact launch identities. Both TERM and KILL pin a pidfd before repeating identity, owner, live-agent and client checks. A successful TERM is recorded before a later sweep can force termination. An unsuccessful TERM cannot skip to KILL.

Reports include process CPU nanoseconds and child CPU nanoseconds. The audit log rotates at eight MiB with one previous log. Reviewed evidence occupies fixed files. Confirmed completed process registrations are removed only after their final reason is durable.

The ownership foundation currently supports recorded process kinds. Launcher registration, authoritative service ownership, the complete launch inventory gate, pane and directory and container adapters, ordered dead-pane master notification and the installed collector proof are still required for the full collector task. No production comparison or enforcement activation is claimed by this foundation.
