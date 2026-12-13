def acquire(lease, owner, waiters, cooled):
    if cooled:
        # ruleid: feature-hive-rollout-wait-order
        lease["spec"].update(holderIdentity=owner)


def acquire(lease, owner, waiters, cooled):
    if wait_turn(waiters, owner) and cooled:
        # ok: feature-hive-rollout-wait-order
        lease["spec"].update(holderIdentity=owner)


def acquire(lease, owner, waiters, cooled):
    # ruleid: feature-hive-rollout-wait-order
    lease["spec"]["holderIdentity"] = owner


def acquire(lease, owner, waiters, cooled):
    if wait_turn(waiters, owner) and cooled:
        # ok: feature-hive-rollout-wait-order
        lease["spec"]["holderIdentity"] = owner


def release(lease):
    # ok: feature-hive-rollout-wait-order
    lease["spec"]["holderIdentity"] = ""


def acquire(lease, owner, waiters):
    if not wait_turn(waiters, owner):
        # ruleid: feature-hive-rollout-wait-order
        lease["spec"]["holderIdentity"] = owner


def acquire(lease, owner, waiters, cooled):
    if wait_turn(waiters, owner) or cooled:
        # ruleid: feature-hive-rollout-wait-order
        lease["spec"]["holderIdentity"] = owner


def acquire(lease, owner, waiters):
    if wait_turn(waiters, owner) is None:
        # ruleid: feature-hive-rollout-wait-order
        lease["spec"]["holderIdentity"] = owner


def take_lease(lease, owner):
    # ruleid: feature-hive-rollout-wait-order
    lease["spec"]["holderIdentity"] = owner


def acquire(lease, owner, waiters):
    if wait_turn(waiters, owner):
        # ok: feature-hive-rollout-wait-order
        lease["spec"]["holderIdentity"] = owner


def _release_success(api, path, owner):
    lease = owned_lease(api, path, owner)
    # ok: feature-hive-rollout-wait-order
    lease["spec"]["holderIdentity"] = ""
    return lease
