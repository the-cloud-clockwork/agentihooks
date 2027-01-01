# Durable seat inbox on the bus

`SeatInbox` is the expand boundary for inbox delivery on the shared event bus.
Redis inbox storage stays the item source until the migration. Pass an opened `Bus` and the swarm name
to `SeatInbox`, then bind a consumer with the stable seat address and receiving
session identity. The bus owner closes the bus.

`send(address, Message(...))` persists the immutable envelope before publishing.
The message id belongs to the caller and remains stable through outbox retries.
Reusing an id with another address or payload is refused while the message is open. Retries reuse the saved
envelope even after the stream deduplication window expires.

Each swarm and seat pair derives one exact subject and one bounded durable name.
Successor sessions reuse that consumer. `fetch` records the receiving session and
claim revision before returning a receipt. Fetch does not acknowledge delivery.
`confirm(receipt)` checks that session and revision, records confirmation, then
acknowledges. A stale receipt cannot confirm a successor's claim. A replay after
an acknowledgement failure is acknowledged without showing the work again.

Delivery retry timing and the dead letter limit come from the supplied bus queue
policy. Each message has two records in the bus state store: the send record and
the confirmed item. When the message closes in the inbox store, the same step
notes it in the sorted set `closed-names` beside the wake outbox, and the hub's
next inbox wake poll removes the send record, unless the message is still open
in another inbox, as after a hive member's copy of a relayed message was
cancelled. Only the hub's login may delete from a swarm's stream. A removal that
fails is named in the hub log and tried again an hour later. The confirmed item
remains, since it refuses the event when it comes again. A message that closed
before this was built keeps its send record.

This boundary does not resolve aliases, allocate seats, dispatch master pools,
settle action items or migrate existing open mail; its callers supply canonical
seat addresses and preserve their existing task settlement rules.

## Item timer dispatch and compatibility

`agentihooks hub run` registers the existing `InboxWake` arrival and expiry
reactors with `Timers`. An arrival persists the item's first deadline. Each
expiry checks the saved cause and version, calls `wake_item` for that item, and
persists and publishes only its next required deadline. Replayed expiry events
republish the saved continuation without repeating the completed wake. A
settled, missing or information item cancels its deadline.

The ladder retains three wake attempts on separate windows, then master and
operator escalation. Seat binding starts the successor's window; stale
generations cannot advance successor work. Outage time is excluded from the
window, and recent operator input and busy panes retain their protections.
Idle timer dispatch scans no global wake ladder, including when unrelated
items remain pending. The tick retains redelivery and address maintenance;
the hub retains bounded arrival outbox retries and closed record cleanup.

`agentihooks swarm waker` is the workstation compatibility entry point. Its
`waker.run` reconciles running swarms on subscription, reconnect and Redis
notifications; an idle timeout does not call `wake_all`. Workstations retire
that service when all their swarms are hosted or stopped and restore it for a
local swarm. This command is separate from the hub's item timer reactors; its
presence in the source does not establish that a deployment runs it. Inspect
the configured command and workstation unit before changing compatibility
behavior.

The regression contracts `inbox-wake-item-dispatch` and
`inbox-wake-process-restart` exercise idle isolation, a single due item and a
runner killed after its callback completes but before acknowledgement, using
real NATS storage for the restart. `seat-consumer-successor-reuse` also runs
against a NATS server: reconnecting a successor preserves its seat's durable,
refuses the predecessor's receipt and leaves consumer count proportional to
seats. `inbox-wake-ladder-real-server` plays one seat message through the whole
ladder on a NATS server: two readers compete for it, a successor binds and the
server restarts while its timer is pending, and after the third wake it is
raised once to the master and once to the operator as a ledger alert. These
controlled checks complement deployed configuration, restart and consumer
observations; they do not measure production counts.

The idle isolation test also records work after startup reconciliation, with
both an empty inbox and one item whose next deadline is in the future. Six
idle rounds must perform six timer store reads, no other timer store calls,
no inbox event callbacks and no item wakes. These are controlled test counts
for the timer reactor, excluding hub leases and inbox maintenance; they are
separate from production callback costs and pending deadline counts.

The original `inbox-wake`, `inbox-escalation`, `inbox-outage-hold`,
`inbox-seats` and `inbox-wake-admitted-hive` contracts retain their compatibility
regressions and also cover timer delivery. The admitting hive timer case drives
the existing hub reactors and checks that the hive receives one nudge order
while the local pane receives no typed input.

## Claude channel and Codex pump

With `AGENTIHOOKS_BUS=nats` (and `AGENTIHOOKS_BUS_URL`), `InboxStore.send`
publishes every item addressed to a seat to that seat's bus inbox with its item
id; master pool items and items addressed to an agent name stay on Redis alone.
A failed publish keeps the Redis send, prints one warning and skips the bus for `REOPEN_S` seconds.
A hive's login covers only the swarms it was listed for. Mail for any other swarm,
such as a doctor swarm made later, sends no request on the bus; the hub's recheck
delivers it.

`SeatFeed` binds the receiver's current seat consumer. One settle and one wait
are a round, in which the feed asks once for the seat and whether it was left;
the claim of pending mail keeps its own check. The Claude inbox channel waits on
it instead of the Redis notify channel, claims and pushes through the Redis
store as before, and confirms each bus receipt once its item leaves pending. The
Codex pump takes its wake from the feed instead of the Redis notify channel,
reserves through the dispatcher as before, and confirms a receipt once the
accepted delivery moves its item. When its store supports change questions, each
idle look of the Codex pump asks once whether its mail, seat, held items or
executions changed. Only news or its ten second reconcile reads the feed and
execution; app server polling and approval resolution continue every look.
Mail with no bus delivery arrives at the pump's next look and at the channel's
Redis recheck. Every reservation and publication still checks the execution;
a stood down pump with no news stops at its reconcile. Other stores keep the
feed check on every look. A bus failure raises
`FeedError` once, closes the feed and reopens it after `REOPEN_S` seconds;
meanwhile both transports keep delivering from Redis. Without the setting both
run on Redis notify as before.
