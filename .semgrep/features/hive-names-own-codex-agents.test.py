class HerdrRuntime:
    # ruleid: feature-hive-names-own-codex-agents
    def live_names(self) -> set[str]:
        managed = self._managed_agents()
        return {
            name
            for name, agent in managed.items()
            if live_binding.server_alive(self._managed_record(agent)) is not False
        }


class HerdrRuntime:
    # ruleid: feature-hive-names-own-codex-agents
    def live_names(self) -> set[str]:
        managed = self._managed_agents()
        here = socket.gethostname()
        return {
            name
            for name, agent in managed.items()
            if live_binding.server_alive(self._managed_record(agent)) is not False
        }


class HerdrRuntime:
    # ok: feature-hive-names-own-codex-agents
    def live_names(self) -> set[str]:
        managed = self._managed_agents()
        here = socket.gethostname()
        records = {name: self._managed_record(agent) for name, agent in managed.items()}
        names = {
            name
            for name, record in records.items()
            if not (record is not None and record.host_id and record.host_id != here)
            and live_binding.server_alive(record) is not False
        }
        return names
