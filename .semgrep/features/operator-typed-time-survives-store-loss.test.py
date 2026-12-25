# ok: feature-operator-typed-time-survives-store-loss
def heard(prompt, redis, slug, name, at):
    typed = keep_typed(prompt, None, at)
    idle.begin_turn(redis, slug, name, at)
    typed_time.send(redis, slug, name)
    return True


# ruleid: feature-operator-typed-time-survives-store-loss
def heard(prompt, redis, slug, name, at):
    idle.begin_turn(redis, slug, name, at)
    # ruleid: feature-operator-typed-time-survives-store-loss
    idle.prompted(redis, slug, name, at)
    return True


def send(redis, slug, name):
    kept = last(slug, name)
    at = max(kept or 0, typed)
    # ok: feature-operator-typed-time-survives-store-loss
    idle.prompted(redis, slug, name, at)


# ok: feature-operator-typed-time-survives-store-loss
def _prompt_steps(budget, payload, session_id):
    _keep_typed_time(payload)
    _prompt_secrets(payload)
    budget.run("swarm_heartbeat", _swarm_heartbeat, "working")


# ruleid: feature-operator-typed-time-survives-store-loss
def _prompt_steps(budget, payload, session_id):
    _prompt_secrets(payload)
    budget.run("swarm_heartbeat", _swarm_heartbeat, "working")
