import functools
from pathlib import Path
from typing import Any, Protocol


class Delivering(Protocol):
    def deliver(self, job: str, token: str, report: Path) -> None: ...


class Unsafe(Delivering):
    def deliver(self, job: str, token: str, report: Path) -> None:
        self: Any
        # ruleid: lab-delivery-call-unretried
        url = self.client.upload_url(job, token, "report")
        # ruleid: lab-delivery-call-unretried
        self.client.put(url, report)
        # ruleid: lab-delivery-call-unretried
        self.client.complete(job, token, "passed")


class Safe(Delivering):
    def deliver(self, job: str, token: str, report: Path) -> None:
        self: Any
        # ok: lab-delivery-call-unretried
        url = self._answered(functools.partial(self.client.upload_url, job, token, "report"))
        # ok: lab-delivery-call-unretried
        self._answered(functools.partial(self.client.put, url, report))
        # ok: lab-delivery-call-unretried
        self._answered(functools.partial(self.client.complete, job, token, "passed"))
