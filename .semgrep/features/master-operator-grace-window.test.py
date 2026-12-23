# ok: feature-master-operator-grace-window
def _hand_off(store, slug, agent, text, reason, ledger):
    transfer = transfers.record(store, slug, agent, reason, text, now_ms())
    operator_grace.hand_off(store, slug, agent, now_ms())
    return transfer


# ruleid: feature-master-operator-grace-window
def _hand_off(store, slug, agent, text, reason, ledger):
    transfer = transfers.record(store, slug, agent, reason, text, now_ms())
    store.put_agent(slug, replace(agent, state="finished"))
    return transfer
