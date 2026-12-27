def renames_a_live_session(store: object, slug: str, agent: object, account: str) -> None:
    # ruleid: feature-master-login-dead-sessions-move
    store.put_agent(slug, replace(agent, account=account))


def moves(put: object, slug: str, agent: object, account: str) -> None:
    # ok: feature-master-login-dead-sessions-move
    put(slug, replace(agent, account=account))


def rebinds_a_pane(store: object, slug: str, agent: object, pane: str) -> None:
    # ok: feature-master-login-dead-sessions-move
    store.put_agent(slug, replace(agent, pane_id=pane))
