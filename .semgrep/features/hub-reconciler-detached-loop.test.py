def main_lane(bus, clock):
    # ruleid: feature-hub-reconciler-detached-loop
    return Registry(
        [*REACTORS, Timers(bus, clock).reactor(), Reconciler(bus, clock=clock).reactor()],
        detached=WaitEnds(clock=clock).reactors(),
    )


def detached(bus, clock):
    # ok: feature-hub-reconciler-detached-loop
    return Registry(
        [*REACTORS, Timers(bus, clock).reactor()],
        detached=[*WaitEnds(clock=clock).reactors(), Reconciler(bus, clock=clock).reactor()],
    )
