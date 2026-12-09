def refresh(runtime, found, deadline):
    # ok: feature-quota-compute-in-worker
    return cpu_worker.WORKER.run(quota_compute.JOB, found, deadline)


def refresh(runtime, found, deadline):
    # ruleid: feature-quota-compute-in-worker
    return runtime.quota_capacity(found)


def refresh(runtime, found, deadline):
    # ruleid: feature-quota-compute-in-worker
    return quota_compute.compute(found)


def compute(found):
    # ruleid: feature-quota-compute-in-worker
    env = os.environ
    # ruleid: feature-quota-compute-in-worker
    return capacity.apply(found)


def compute(found):
    # ok: feature-quota-compute-in-worker
    return capacity._allocate(None, found)


def refresh(runtime, found, deadline):
    with tick.PLACING:
        # ruleid: feature-quota-compute-in-worker
        return cpu_worker.WORKER.run(quota_compute.JOB, found, deadline)


def refresh(runtime, found, deadline):
    # ruleid: feature-quota-compute-in-worker
    return capacity.apply(found)


def refresh(runtime, found, deadline):
    with tick.PLACING:
        # ok: feature-quota-compute-in-worker
        return capacity.apply(found)


def refresh(runtime, found, deadline):
    # ruleid: feature-quota-compute-in-worker
    return runtime.quota_accept(found)


def refresh(runtime, found, deadline):
    with tick.PLACING:
        # ok: feature-quota-compute-in-worker
        return runtime.quota_accept(found)


def refresh(runtime, found, deadline):
    # ruleid: feature-quota-compute-in-worker
    return cpu_worker.WORKER.run(quota_compute.JOB, dict(os.environ), deadline)

