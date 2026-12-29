import argparse
import hmac
import json
import os
import re
import signal
import sys
import threading
import traceback
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, NoReturn

from scripts.ci_lab.head_notice import signature as signed
from scripts.ci_lab.webhooks import NOTICE_SECRET_ENV, LabIntake, envelope, head_events, notice_event
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.hub.pulls import Observation, Pulls, suite_result
from scripts.hub.webhook_deliveries import DeliveryLog

SECRET_ENV = "AGENTIHOOKS_GITHUB_WEBHOOK_SECRET"
NO_SECRET = f"{SECRET_ENV} must be set to verify GitHub webhooks"
PATH = "/github"
NOTICE_PATH = "/lab/head"
ROUTES = (PATH, NOTICE_PATH)
UNVERIFIED = frozenset({401, 404, 411, 413})
SIGNATURE = "X-Hub-Signature-256"
PORT = 8790
MAX_BODY = 25 * 1024 * 1024
REQUEST_TIMEOUT_S = 10
QUEUE_ACTIONS = {"enqueued": True, "dequeued": False}
LOGGED_HEADERS = ("X-GitHub-Delivery", "X-GitHub-Event")
LOGGED_HEADER_CHARS = 64
QUEUED_PULL = re.compile(r"/pr-([0-9]+)-")
RepositoryEvent = tuple[str, str, str, dict[str, object]]
FinishedSuite = tuple[str, str, int, dict[str, object]]
ACTIONS_APP = "github-actions"


def verify(secret: bytes, body: bytes, signature: str | None) -> bool:
    if not secret or not signature:
        return False
    return hmac.compare_digest(signature.encode(), signed(secret, body).encode())


def observations(name: str | None, payload: dict) -> list[Observation]:
    if name == "pull_request":
        pull = payload["pull_request"]
        state = "merged" if pull["merged"] else pull["state"]
        return [Observation(pull["html_url"], state, pull["head"]["sha"], QUEUE_ACTIONS.get(payload["action"]))]
    if name == "check_suite" and payload["action"] == "completed":
        suite = payload["check_suite"]
        result = {str(suite["id"]): suite_result(suite["app"], suite["conclusion"])}
        repository = payload["repository"]["html_url"]
        return [
            Observation(f"{repository}/pull/{pull['number']}", checks_head=suite["head_sha"], suites=result)
            for pull in suite["pull_requests"]
        ]
    return []


def repository_events(name: str | None, payload: dict[str, Any]) -> list[RepositoryEvent]:
    """Return the repository events a GitHub delivery names: a merge group asking for checks and a published
    release, each with its repository, event kind, change identity and data."""
    if name == "merge_group" and payload["action"] == "checks_requested":
        group = payload["merge_group"]
        ref = str(group.get("head_ref", ""))
        number = QUEUED_PULL.search(ref)
        data: dict[str, object] = {"head": group["head_sha"], "base": group["base_sha"], "head_ref": ref}
        data["number"] = int(number.group(1)) if number else None
        return [(payload["repository"]["html_url"], "merge_group.requested", group["head_sha"], data)]
    if name == "release" and payload["action"] == "published":
        tag, url = payload["release"]["tag_name"], payload["release"]["html_url"]
        named: dict[str, object] = {"tag": tag, "url": url}
        return [(payload["repository"]["html_url"], "release.published", tag, named)]
    return []


def finished_suites(name: str | None, payload: dict[str, Any]) -> list[FinishedSuite]:
    """Return the check suite of GitHub Actions a delivery reports completed, with its repository, id, the time it
    was updated in epoch milliseconds and its head and conclusion, whether or not it names a pull request."""
    if name != "check_suite" or payload["action"] != "completed":
        return []
    suite = payload["check_suite"]
    app: dict[str, Any] = suite["app"] or {}
    if app.get("slug") != ACTIONS_APP:
        return []
    updated = suite.get("updated_at")
    at = int(datetime.fromisoformat(updated).timestamp() * 1000) if updated else 1
    data: dict[str, object] = {"head": suite["head_sha"], "conclusion": suite["conclusion"]}
    return [(payload["repository"]["html_url"], str(suite["id"]), at, data)]


class LazyPulls:
    def __init__(self, bus: Bus, index: Bus | None = None) -> None:
        self._bus = bus
        self._index = index
        self._pulls: Pulls | None = None
        self._lock = threading.Lock()

    def _hub(self) -> Pulls:
        with self._lock:
            if self._pulls is None:
                self._pulls = Pulls(self._bus, index=self._index)
            return self._pulls

    def observe(self, seen: Observation) -> None:
        self._hub().observe(seen)

    def announce(self, repository: str, kind: str, ident: str, data: dict[str, object]) -> None:
        """Publish a repository event through the pull tracker, opening it on first use."""
        self._hub().announce(repository, kind, ident, data)

    def finished(self, repository: str, suite: str, at: int, data: dict[str, object]) -> None:
        """Publish a completed check suite through the pull tracker, opening it on first use."""
        self._hub().finished(repository, suite, at, data)


class Ingress:
    def __init__(self, pulls: Pulls | LazyPulls, secret: bytes, lab: LabIntake | None = None) -> None:
        if not secret:
            raise ValueError(NO_SECRET)
        self._pulls = pulls
        self._secret = secret
        self._lab = lab

    def receive(self, headers: Mapping[str, str], body: bytes) -> int:
        if not verify(self._secret, body, headers.get(SIGNATURE)):
            return 401
        name = headers.get("X-GitHub-Event")
        try:
            payload = json.loads(body)
            seen = observations(name, payload)
            changes = repository_events(name, payload)
            suites = finished_suites(name, payload)
        except (ValueError, KeyError, TypeError):
            return 400
        heads = self._heads(name, payload)
        status = self._record(seen, heads or [], changes, suites)
        return 400 if heads is None and status == 200 else status

    def _heads(self, name: str | None, payload: Any) -> list[Envelope] | None:
        if self._lab is None:
            return []
        try:
            return [envelope(head) for head in head_events(name, payload)]
        except (ValueError, KeyError, TypeError):
            return None

    def notice(self, headers: Mapping[str, str], body: bytes) -> int:
        """Answer a lab head notice from the agents' push path: 404 without the lab, 401 unless the lab secret signed it."""
        if self._lab is None:
            return 404
        if not verify(self._lab.secret, body, headers.get(SIGNATURE)):
            return 401
        try:
            heads = [envelope(notice_event(json.loads(body)))]
        except (ValueError, KeyError, TypeError):
            return 400
        return self._record([], heads, [], [])

    def _record(
        self,
        seen: list[Observation],
        heads: list[Envelope],
        changes: list[RepositoryEvent],
        suites: list[FinishedSuite],
    ) -> int:
        try:
            if self._lab is not None:
                self._lab.publish(heads)
            for observed in seen:
                self._pulls.observe(observed)
            for change in changes:
                self._pulls.announce(*change)
            for suite in suites:
                self._pulls.finished(*suite)
        except Exception:
            print("hub: GitHub webhook could not record the event", file=sys.stderr)
            traceback.print_exc()
            return 503
        return 200


def handler(ingress: Ingress, audit: DeliveryLog | None = None) -> type[BaseHTTPRequestHandler]:
    class Webhook(BaseHTTPRequestHandler):
        timeout = REQUEST_TIMEOUT_S

        def do_POST(self) -> None:
            body = b""
            length = str(self.headers.get("Content-Length"))
            if self.path not in ROUTES:
                status = 404
            elif not length.isdecimal():
                status = 411
            elif int(length) > MAX_BODY:
                status = 413
            else:
                answer = ingress.receive if self.path == PATH else ingress.notice
                body = self.rfile.read(int(length))
                status = answer(self.headers, body)
            if audit is not None and status not in UNVERIFIED:
                try:
                    audit.record({key: self.headers.get(key, "") for key in LOGGED_HEADERS}, body, status)
                except Exception:
                    print("github-webhook: could not retain delivery answer", file=sys.stderr)
                    status = 503
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            delivery, name = (str(self.headers.get(key))[:LOGGED_HEADER_CHARS] for key in LOGGED_HEADERS)
            print(f"github-webhook: delivery {delivery} event {name} answered {status}", file=sys.stderr)

        def log_message(self, format, *args):
            pass

    return Webhook


def _interrupted(*_: object) -> NoReturn:
    sys.exit(0)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks github-webhook")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--delivery", help="Find a retained GitHub delivery answer without starting the receiver")
    args = parser.parse_args(argv)
    secret = os.environ.get(SECRET_ENV, "").encode()
    if not secret and args.delivery is None:
        print(f"agentihooks github-webhook: {NO_SECRET}", file=sys.stderr)
        return 2
    config = replace(BusConfig.from_environ(os.environ), provision=False)
    bus = open_bus(config)
    index = open_bus(replace(config, scoped=False)) if config.scoped else None
    audit = DeliveryLog(index or bus)
    if args.delivery is not None:
        try:
            found = audit.find(args.delivery)
            print(json.dumps(found))
            return 0 if found is not None else 1
        finally:
            bus.close()
            if index is not None:
                index.close()
    lab_secret = os.environ.get(NOTICE_SECRET_ENV, "").encode()
    lab = LabIntake(bus.lab_heads, lab_secret) if lab_secret else None
    server = ThreadingHTTPServer((args.host, args.port), handler(Ingress(LazyPulls(bus, index), secret, lab), audit))
    previous = signal.signal(signal.SIGINT, _interrupted)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        bus.close()
        if index is not None:
            index.close()
        signal.signal(signal.SIGINT, previous)
