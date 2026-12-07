def main_lane(bus, clock):
    # ruleid: feature-hub-reconciler-detached-loop
    return Registry(
        [*REACTORS, Timers(bus, clock).reactor(), Reconciler(bus, clock=clock).reactor()],
        own_loop=WaitEnds(clock=clock).reactors(),
    )


def own_loop(bus, clock):
    # ruleid: feature-hub-reconciler-detached-loop
    return Registry([Timers(bus, clock).reactor()], own_loop=[Reconciler(bus, clock=clock).reactor()])


def detached(bus, clock):
    # ok: feature-hub-reconciler-detached-loop
    return Registry(
        [*REACTORS, Timers(bus, clock).reactor()],
        own_loop=WaitEnds(clock=clock).reactors(),
        detached=[Reconciler(bus, clock=clock).reactor()],
    )
