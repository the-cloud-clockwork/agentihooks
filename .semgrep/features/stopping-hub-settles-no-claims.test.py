def settles_while_stopping(hub, free):
    try:
        # ruleid: feature-stopping-hub-settles-no-claims
        free.settle(hub.at_work)
    except Exception:
        print("hub: the free hub is not known")


def settles_before_the_mark_is_read(hub, free):
    # ruleid: feature-stopping-hub-settles-no-claims
    free.settle(hub.at_work)
    if hub.stopped.is_set():
        return
    hub.look(free.known)


def reads_at_work_after_the_mark(hub, free):
    if hub.stopped.is_set():
        return
    # ruleid: feature-stopping-hub-settles-no-claims
    free.settle(hub.at_work)


def reads_at_work_after_the_mark_into_a_name(hub, free):
    if hub.stopped.is_set():
        return
    at_work = hub.at_work
    # ruleid: feature-stopping-hub-settles-no-claims
    free.settle(at_work)


def settles_only_while_running(hub, free):
    at_work = hub.at_work
    if hub.stopped.is_set():
        return
    try:
        # ok: feature-stopping-hub-settles-no-claims
        free.settle(at_work)
    except Exception:
        print("hub: the free hub is not known")
    hub.look(free.known)
