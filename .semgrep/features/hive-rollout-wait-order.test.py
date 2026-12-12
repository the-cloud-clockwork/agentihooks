def acquire(lease, owner, waiters, cooled):
    if cooled:
        # ruleid: feature-hive-rollout-wait-order
        lease["spec"].update(holderIdentity=owner)


def acquire(lease, owner, waiters, cooled):
    if cooled and wait_turn(waiters, owner):
        # ok: feature-hive-rollout-wait-order
        lease["spec"].update(holderIdentity=owner)


def acquire(lease, owner, waiters, cooled):
    # ruleid: feature-hive-rollout-wait-order
    lease["spec"]["holderIdentity"] = owner


def acquire(lease, owner, waiters, cooled):
    if cooled and wait_turn(waiters, owner):
        # ok: feature-hive-rollout-wait-order
        lease["spec"]["holderIdentity"] = owner


def release(lease):
    # ok: feature-hive-rollout-wait-order
    lease["spec"]["holderIdentity"] = ""
