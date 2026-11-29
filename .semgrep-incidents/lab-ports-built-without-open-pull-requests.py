from collections.abc import Callable
from typing import Protocol


class Ports:
    def __init__(self, inbox: object, checks: object, open_pulls: Callable[[str], object] | None = None) -> None:
        self.inbox, self.checks, self.open_pulls = inbox, checks, open_pulls


class Build(Protocol):
    def build(self, environ: dict[str, str]) -> Ports: ...


class NoReader(Build):
    def build(self, environ: dict[str, str]) -> Ports:
        # ruleid: lab-ports-built-without-open-pull-requests
        return Ports(environ["CI_LAB_INBOX"], environ["CI_LAB_CHECKS"])


class ReaderNamedNone(Build):
    def build(self, environ: dict[str, str]) -> Ports:
        # ruleid: lab-ports-built-without-open-pull-requests
        return Ports(environ["CI_LAB_INBOX"], environ["CI_LAB_CHECKS"], open_pulls=None)


class WithReader(Build):
    def build(self, environ: dict[str, str]) -> Ports:
        # ok: lab-ports-built-without-open-pull-requests
        return Ports(environ["CI_LAB_INBOX"], environ["CI_LAB_CHECKS"], open_pulls=lambda repo: [])


def elsewhere() -> Ports:
    # ok: lab-ports-built-without-open-pull-requests
    return Ports("inbox", "checks")
