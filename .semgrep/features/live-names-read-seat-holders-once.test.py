class Each:
    # ruleid: live-names-read-seat-holders-once
    def live_names(self, *, others: bool = True) -> set[str]:
        managed = self._managed_agents()
        records = {name: self._managed_record(agent) for name, agent in managed.items()}
        return {name for name, record in records.items() if record is not None}


class Once:
    # ok: live-names-read-seat-holders-once
    def live_names(self, *, others: bool = True) -> set[str]:
        managed = self._managed_agents()
        with live_binding.one_look():
            records = {name: self._managed_record(agent) for name, agent in managed.items()}
        return {name for name, record in records.items() if record is not None}
