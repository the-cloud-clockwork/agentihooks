def acquire(api, path, lease, owner, window, now, cooled):
    if cooled:
        # ruleid: feature-hive-rollout-acquire-window-room
        lease["spec"].update(holderIdentity=owner)
        api.request("PUT", path, lease)
    return lease


def acquire(api, path, lease, owner, window, now, cooled):
    # ruleid: feature-hive-rollout-acquire-window-room
    lease["spec"]["holderIdentity"] = owner
    return lease


def acquire(api, path, lease, owner, window, now, cooled):
    if cooled and has_room(window, now):
        # ok: feature-hive-rollout-acquire-window-room
        lease["spec"].update(holderIdentity=owner)
        api.request("PUT", path, lease)
    return lease


def release(api, path, lease):
    # ok: feature-hive-rollout-acquire-window-room
    lease["spec"]["holderIdentity"] = ""
    return lease
