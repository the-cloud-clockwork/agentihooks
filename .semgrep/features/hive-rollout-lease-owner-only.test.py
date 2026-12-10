def steal_lease(lease, owner):
    # ruleid: feature-hive-rollout-lease-owner-only
    lease["spec"]["holderIdentity"] = owner
    return lease


def through_rollout(api, namespace, name, owner):
    from scripts.hive.rollout import acquire

    # ok: feature-hive-rollout-lease-owner-only
    acquire(api, namespace, name, owner)
