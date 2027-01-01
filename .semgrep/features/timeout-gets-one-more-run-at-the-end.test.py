class DroppedForever:
    # ruleid: feature-timeout-gets-one-more-run-at-the-end
    def pytest_sessionfinish(self):
        for nodeid, crashes in self.crashes.items():
            failed = self.crash_failed.get(nodeid, True)
            self._write(nodeid, self.attempts[nodeid], failed, self.errors[nodeid])


class RetriedOnce:
    # ok: feature-timeout-gets-one-more-run-at-the-end
    def pytest_sessionfinish(self, session=None):
        if session is not None:
            self._retry_timeouts_once(session)
        for nodeid, crashes in self.crashes.items():
            failed = self.crash_failed.get(nodeid, True)
            self._write(nodeid, self.attempts[nodeid], failed, self.errors[nodeid])
