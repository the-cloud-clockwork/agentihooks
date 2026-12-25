from abc import ABC, abstractmethod

SLICE_MS = 10_000


class Poller(ABC):
    @abstractmethod
    def poll(self) -> None: ...


class Sweeping(Poller):
    def poll(self) -> None:
        # ruleid: hub-pulls-poll-unbounded-sweep
        for url in self._open():
            try:
                seen = self._fetch(url)
            except KeyError:
                continue
            self.observe(seen)


class Sliced(Poller):
    def poll(self) -> None:
        now = self._clock()
        # ok: hub-pulls-poll-unbounded-sweep
        for url in self._open():
            if self._clock() >= now + SLICE_MS:
                self._pause(url)
                return
            try:
                seen = self._fetch(url)
            except KeyError:
                continue
            self.observe(seen)


class CheckedAfterFetch(Poller):
    def poll(self) -> None:
        now = self._clock()
        # ruleid: hub-pulls-poll-unbounded-sweep
        for url in self._open():
            try:
                seen = self._fetch(url)
            except KeyError:
                continue
            self.observe(seen)
            if self._clock() >= now + SLICE_MS:
                self._pause(url)
                return


class GuardedAndSliced(Poller):
    def poll(self) -> None:
        now = self._clock()
        # ok: hub-pulls-poll-unbounded-sweep
        for url in self._open():
            if not self._guard():
                return
            if self._clock() >= now + SLICE_MS:
                self._pause(url)
                return
            self._publish(url)
            try:
                seen = self._fetch(url)
            except KeyError as exc:
                if self._limited(exc):
                    break
                continue
            self.observe(seen)
