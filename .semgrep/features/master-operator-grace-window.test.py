# ok: feature-master-operator-grace-window
def _hand_off(store, slug, agent, text, reason, ledger):
    waits.settle_notices(InboxStore(store.redis), agent, "a handoff")
    envelope = handoff_envelope.build(store, slug, agent, reason, [], now_ms())
    transfer = transfers.record(store, slug, agent, reason, text, now_ms())
    at = now_ms()
    if agent.lane == MASTER and operator_grace.held(store.redis, slug, agent.name, at):
        operator_grace.hold_handoff(store, slug, agent.name, at)
        return envelope, transfer, True
    store.put_agent(slug, replace(agent, state="finished"))
    exits.settle(InboxStore(store.redis), agent.name, agent.seat, "handed off its seat")
    return envelope, transfer, False


# ruleid: feature-master-operator-grace-window
def _hand_off(store, slug, agent, text, reason, ledger):
    waits.settle_notices(InboxStore(store.redis), agent, "a handoff")
    envelope = handoff_envelope.build(store, slug, agent, reason, [], now_ms())
    transfer = transfers.record(store, slug, agent, reason, text, now_ms())
    store.put_agent(slug, replace(agent, state="finished"))
    exits.settle(InboxStore(store.redis), agent.name, agent.seat, "handed off its seat")
    return envelope, transfer, False
