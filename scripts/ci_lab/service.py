"""The scheduler port: the lease API workers call, GET /capacity from a load snapshot and GET /grades/<sha> with every
grade of one commit."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from scripts.ci_lab import lease_api, loads
from scripts.ci_lab.capacity import Load, document

__all__ = ["GRADES", "Routes", "graded", "serve"]

CAPACITY = "/capacity"
GRADES = "/grades/"
SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def graded(grades: Callable[[str], Sequence[Mapping[str, Any]]], path: str) -> lease_api.Reply | None:
    """Answer GET /grades/<sha> with every grade of that commit, on the scheduler port and the metrics port alike; None
    for any other path."""
    if not path.startswith(GRADES):
        return None
    head = path.removeprefix(GRADES)
    if not SHA.fullmatch(head):
        return 400, {"error": "a grade lookup names one full commit sha"}
    return 200, {"head": head, "grades": list(grades(head))}


@dataclass(frozen=True)
class Routes:
    """What the scheduler port answers from: the lease API, the load snapshot, the grades of a commit and the loads a
    node's warmer asks for, from a call's method, query and body."""

    lease: lease_api.Answer
    snapshot: Callable[[], Load | None]
    grades: Callable[[str], Sequence[Mapping[str, Any]]]
    loads: Callable[[str, str, bytes], lease_api.Reply] | None = None

    def respond(self, method: str, target: str, raw: bytes, authorization: str | None) -> lease_api.Reply:
        """Answer GET /capacity, GET /grades/<sha> and GET and POST /loads here and every other request through the
        lease API; capacity answers 503 before the first load snapshot is built."""
        url = urlsplit(target)
        path = url.path
        if self.loads is not None and path == loads.PATH and method in ("GET", "POST"):
            return self.loads(method, url.query, raw)
        if method == "GET" and path == CAPACITY:
            load = self.snapshot()
            if load is None:
                return 503, {"error": "the load snapshot is not built yet"}
            return 200, document(load)
        found = graded(self.grades, path) if method == "GET" else None
        return self.lease(method, target, raw, authorization) if found is None else found


def serve(host: str, port: int, routes: Routes) -> ThreadingHTTPServer:
    """Bind the scheduler port's routes on host and port; the caller runs serve_forever."""
    return lease_api.bind(host, port, routes.respond, observed=True)
