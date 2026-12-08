def unbounded(future):
    # ruleid: feature-nats-loop-timeout
    future.result()
    # ruleid: feature-nats-loop-timeout
    future.result(None)
    # ruleid: feature-nats-loop-timeout
    future.result(timeout=None)


def bounded(future, timeout):
    # ok: feature-nats-loop-timeout
    future.result(timeout=timeout)
    # ok: feature-nats-loop-timeout
    future.result(30)
