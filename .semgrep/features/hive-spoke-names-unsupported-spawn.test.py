def _spawn(self, event, key, revision, heartbeat):
    outcome = self.runtime.spawn(request)
    if not outcome.ok:
        # ruleid: feature-hive-spoke-names-unsupported-spawn
        if outcome.status is Status.UNAVAILABLE:
            raise SpawnUnavailable(f"spawn {outcome.status}: {outcome.detail}", outcome.detail)
        raise RuntimeError(f"spawn {outcome.status}: {outcome.detail}")


def _spawn(self, event, key, revision, heartbeat):
    outcome = self.runtime.spawn(request)
    if not outcome.ok:
        # ruleid: feature-hive-spoke-names-unsupported-spawn
        if outcome.status in (Status.UNAVAILABLE, Status.REFUSED):
            raise SpawnUnavailable(f"spawn {outcome.status}: {outcome.detail}", outcome.detail)
        raise RuntimeError(f"spawn {outcome.status}: {outcome.detail}")


def _spawn(self, event, key, revision, heartbeat):
    if self.config.room_at_launch and (refused := admission.refusal(self._room(take=False))):
        # ok: feature-hive-spoke-names-unsupported-spawn
        raise SpawnUnavailable(f"spawn refused: {refused}", "")
    outcome = self.runtime.spawn(request)
    if not outcome.ok:
        harness = outcome.value.get("harness", "") if isinstance(outcome.value, dict) else ""
        # ok: feature-hive-spoke-names-unsupported-spawn
        if outcome.status is Status.UNAVAILABLE or (outcome.status is Status.UNSUPPORTED and not harness):
            raise SpawnUnavailable(f"spawn {outcome.status}: {outcome.detail}", outcome.detail)
        raise RuntimeError(f"spawn {outcome.status}: {outcome.detail}")
