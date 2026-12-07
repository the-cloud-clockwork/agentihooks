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
        # ok: feature-hive-spoke-names-unsupported-spawn
        if outcome.status in (Status.UNAVAILABLE, Status.UNSUPPORTED):
            raise SpawnUnavailable(f"spawn {outcome.status}: {outcome.detail}", outcome.detail)
        raise RuntimeError(f"spawn {outcome.status}: {outcome.detail}")
