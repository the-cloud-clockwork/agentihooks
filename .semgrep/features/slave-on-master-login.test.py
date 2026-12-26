class HiveLaunch:
    # ruleid: feature-slave-on-master-login
    def _select(self, config, lane, task):
        found = self._account_selection(placing, harness)
        return self._record_wait(lane, task, found)

    # ok: feature-slave-on-master-login
    def _select(self, config, lane, task):
        rows = self.rows()
        if lane == SLAVE and harness == CLAUDE:
            shared = self._slave_selection(config, account)
            return self._record_wait(lane, task, shared)
        found = self._account_selection(placing, harness)
        return self._record_wait(lane, task, found)


class HerdrRuntime:
    # ruleid: feature-slave-on-master-login
    def _route_kind(self, lane, harness, task, forced=()):
        if forced or master_claude_login.enabled(lane, harness):
            return "interactive"
        return task.get("route_kind") or "subscription"

    # ok: feature-slave-on-master-login
    def _route_kind(self, lane, harness, task, forced=()):
        if forced or master_claude_login.enabled(lane, harness):
            return "interactive"
        if slave_login.shares(lane, harness):
            return "interactive"
        return task.get("route_kind") or "subscription"
