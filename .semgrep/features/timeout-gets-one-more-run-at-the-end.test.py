class FinalAtOnce:
    # ruleid: feature-timeout-gets-one-more-run-at-the-end
    def pytest_handlecrashitem(self, crashitem, report, sched):
        self.crashes[crashitem] = self.crashes.get(crashitem, 0) + 1
        if str(report.longrepr).startswith("Timeout: "):
            self.timeouts[crashitem] = self.timeouts.get(crashitem, 0) + 1
        sched.release()


class HeldBack:
    # ok: feature-timeout-gets-one-more-run-at-the-end
    def pytest_handlecrashitem(self, crashitem, report, sched):
        self.crashes[crashitem] = self.crashes.get(crashitem, 0) + 1
        if str(report.longrepr).startswith("Timeout: "):
            self.timeouts[crashitem] = self.timeouts.get(crashitem, 0) + 1
            if self.crashes[crashitem] == 1:
                sched.hold_back(crashitem)
                report.outcome = "rerun"
        sched.release()
