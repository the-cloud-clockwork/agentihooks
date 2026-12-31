# Owned resource collection

The lifecycle sweep calls `sweep_owned` under its existing lock and shares its process snapshot. `POLICIES` is the canonical resource policy table. It names each resource kind, owner, liveness evidence, confirmation grace and graceful and forced actions.

`record_process` stores independent boot, process and kernel start identities for the launched process and its owner. Missing identity is retained as an uncertain observation. An unknown owner, changed boot or process identity, protected service, live agent or uncertain descendant prevents a signal. Registration never adopts an older process by name.

Server cleanup requires both kernel connection evidence and a fresh server-owned client count. A missing publisher, unreadable descriptor, unknown socket or stale zero count preserves the server. A positive client count protects it until the server updates that count.

The first confirmed owner loss starts a persisted grace clock based on uptime. Every sweep writes its decision and reason. `act=True` alone permits no signal. After independent comparison with the live machine, `approve_audit` records comparison evidence for every audited candidate and binds it to that machine boot, policy and exact launch identities. Both TERM and KILL pin a pidfd before repeating identity, owner, live-agent and client checks. A successful TERM is recorded before a later sweep can force termination. An unsuccessful TERM cannot skip to KILL.

Reports include process CPU nanoseconds and child CPU nanoseconds. The audit log rotates at eight MiB with one previous log. Reviewed evidence occupies fixed files. Confirmed completed process registrations are removed only after their final reason is durable.

The launch inventory check scans Python process creation, forks, import and constructor aliases, injected constructors, MCP transport connections, declared pane and viewer boundaries and shell command texts. Every discovered asynchronous start needs an entry in `process_launches.json` naming a policy kind. Synchronous subprocess calls use the bounded-child policy. Removed starts and unknown kinds also fail the check. New delegated or third-party launch APIs need a matching scanner boundary and regression.

CI's repository inventory test always runs the check. The local prepush step also runs it while its registered hold remains live. That step uses the existing red development runs per landing metric and its forty-eight-hour review; retiring that local step leaves the CI contract in place.

Agent and operator session kinds are protected automatically. Their launch metadata can be retired after the exact recorded process ends; collection never signals their live process.

The ownership foundation currently supports recorded process kinds. The static inventory classifies code sites; it does not create launch records or prove owner and client state. Launcher registration, authoritative service ownership, automatic policy activation for future recorded resources, pane and directory and container adapters, ordered dead-pane master notification and the installed collector proof are still required for the full collector task. No production comparison or enforcement activation is claimed by this foundation.

Detached tool daemons reserve a launch ticket before `Popen`. The ticket captures the state directory's boot, device and inode as the shared service owner. The transient ensuring command is not the owner. Records live in the machine user's durable home, including when a proof uses a temporary daemon state directory. Both the parent and the server entry claim the same ticket with the exact child PID and kernel start time. A lock keeps a late parent claim from erasing server-owned evidence. A failed ticket write prevents spawning; an unclaimed ticket stays uncertain and visible.

A self-claimed stateless HTTP server has no logical sessions between requests. A complete kernel socket observation can therefore prove no connected client for that recorded mode. Connected or unknown descriptors still protect it. Sessionful or unreported protocol modes retain the existing fresh server evidence requirement. The protocol mode is included in the audited launch fingerprint. A live or unreadable owner directory is kept; only a positively absent or replaced original directory begins the existing confirmation grace. Collection remains log only until its audit is reviewed.
