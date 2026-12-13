def steal_lease(lease, owner):
    # ruleid: feature-hive-rollout-lease-owner-only
    lease["spec"]["holderIdentity"] = owner
    return lease


def steal_lease_by_update(lease, owner):
    # ruleid: feature-hive-rollout-lease-owner-only
    lease["spec"].update(holderIdentity=owner, leaseDurationSeconds=3600)
    return lease


def through_rollout(api, namespace, name, owner):
    from scripts.hive.rollout import acquire

    # ok: feature-hive-rollout-lease-owner-only
    acquire(api, namespace, name, owner)


def clear(api, namespace, name, owner):
    lease = api.request("GET", namespace, name)
    # ok: feature-hive-rollout-lease-owner-only
    lease["spec"]["holderIdentity"] = ""
    return lease


def _release_success(api, path, owner):
    lease = owned_lease(api, path, owner)
    # ok: feature-hive-rollout-lease-owner-only
    lease["spec"]["holderIdentity"] = ""
    return lease
