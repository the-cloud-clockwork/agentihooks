class Red:
    # ruleid: hub-wait-ends-read-members-once
    def handle(self, event: Envelope) -> None:
        end(_held(self.store, event.swarm, event.key))


class Clean:
    # ok: hub-wait-ends-read-members-once
    @scope.one_pass()
    def replied(self, event: Envelope) -> None:
        end(_held(self.store, event.swarm, event.key))

    # ok: hub-wait-ends-read-members-once
    def _suite_finished(self, store: Any, event: Envelope) -> None:
        end(_on_suite(store, event))
