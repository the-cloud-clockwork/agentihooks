class Stalling:
    def _hold(self, name):
        with self._lock:
            if self.stopped.is_set():
                return False
            # ruleid: feature-hub-lease-lock-bookkeeping
            held = self._leases[name].acquire()
            self._holding.add(name)
            return held

    def renew(self):
        with self._lock:
            for name in sorted(self._holding):
                # ruleid: feature-hub-lease-lock-bookkeeping
                self._hold(name)

    def renew_one(self, name):
        # ruleid: feature-hub-lease-lock-bookkeeping
        self._acquire(name)

    def stop(self):
        with self._lock:
            self.stopped.set()
            for held in self._leases.values():
                # ruleid: feature-hub-lease-lock-bookkeeping
                held.release()


class Bookkeeping:
    def _guard(self, name):
        with self._turns[name]:
            # ok: feature-hub-lease-lock-bookkeeping
            return self._acquire(name)

    def renew(self, name):
        if self._turns[name].acquire(blocking=False):
            try:
                # ok: feature-hub-lease-lock-bookkeeping
                self._acquire(name)
            finally:
                self._turns[name].release()

    def _hold(self, name):
        with self._turns[name]:
            # ok: feature-hub-lease-lock-bookkeeping
            held = self._leases[name].acquire()
            with self._lock:
                self._holding.add(name)
            return held

    def stop(self):
        with self._lock:
            self.stopped.set()
            # ok: feature-hub-lease-lock-bookkeeping
            self._holding.clear()
        for name, held in self._leases.items():
            with self._turns[name]:
                # ok: feature-hub-lease-lock-bookkeeping
                held.release()
