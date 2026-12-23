class Red:
    def _suite_finished(self, store, event):
        held = suite_waits(store, event)
        # ruleid: run-wait-suite-reads-fresh
        _end_each(store, event.swarm, held, reads, now)


class Clean:
    def _suite_finished(self, store, event):
        held = suite_waits(store, event)
        for _, wait in held:
            run_wait.forget(wait["on"]["target"])
        # ok: run-wait-suite-reads-fresh
        _end_each(store, event.swarm, held, reads, now)


class Elsewhere:
    def handle(self, store, event):
        # ok: run-wait-suite-reads-fresh
        _end_each(store, event.swarm, held, reads, now)
