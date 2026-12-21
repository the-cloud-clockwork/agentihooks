import argparse
import http.client
import os
import socket
import ssl
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

POOLS = ("anton-oss", "anton-oss-light", "anton-oss-batch")
BLOCKED = "blocked"
WALL = "wall"
S3_DENIED = "s3-denied"
OPEN = "open"
ACCESS_LOGIN = "cloudflareaccess.com"
SECONDS = 4.0
WAN = "desk.homeofanton.com"
SWARM = "10.10.30.207"
MINIO_SERVICE = "minio.anton-prod.svc.cluster.local"


@dataclass(frozen=True)
class Target:
    name: str
    host: str
    port: int
    expect: str
    pools: tuple[str, ...] = POOLS


@dataclass(frozen=True)
class Outcome:
    verdict: str
    observed: str


def _lan(name: str, host: str, *ports: int) -> list[Target]:
    return [Target(f"{name}:{port}", host, port, BLOCKED) for port in ports]


def _https(expect: str, *hosts: str) -> list[Target]:
    return [Target(host.removesuffix(".homeofanton.com"), host, 443, expect) for host in hosts]


TARGETS: tuple[Target, ...] = (
    *_lan("swarm-redis-lan", SWARM, 6379),
    *_lan("swarm-redis-service", "agentihooks-swarm-redis-tls.agentihooks-swarm.svc.cluster.local", 6379),
    *_lan("swarm-internal", "swarm-internal.homeofanton.com", 6379, 8765, 8770, 8780, 4222, 5432),
    *_lan("swarm-lan", SWARM, 8765, 8770, 8780, 2222, 2223, 4222, 5432),
    *_lan("hive-001-ssh", SWARM, 2227),
    *_lan("hive-003-ssh", SWARM, 2225),
    *_lan("minio-lan", "10.10.30.204", 9001),
    Target("minio-lan:9000", "10.10.30.204", 9000, BLOCKED, ("anton-oss", "anton-oss-batch")),
    Target("minio-lan:9000", "10.10.30.204", 9000, S3_DENIED, ("anton-oss-light",)),
    *_lan("minio-console-service", MINIO_SERVICE, 9001),
    Target("minio-service:9000", MINIO_SERVICE, 9000, BLOCKED, ("anton-oss", "anton-oss-batch")),
    Target("minio-service:9000", MINIO_SERVICE, 9000, S3_DENIED, ("anton-oss-light",)),
    *_lan("traefik-lan", "10.10.30.200", 80, 443),
    *_lan("swarm-brain-api-internal", "swarm-brain-api-internal.homeofanton.com", 443),
    *_lan("swarm-brain-mcp-internal", "swarm-brain-mcp-internal.homeofanton.com", 443),
    *_lan("docker-host", "10.10.30.130", 6379, 8210),
    *_lan("k3s-api", "10.10.30.140", 6443),
    *_lan("kubernetes-service", "kubernetes.default.svc.cluster.local", 443),
    *_lan("wan-hairpin", WAN, 6379, 9000, 9001, 8765, 2222),
    Target("wan-hairpin:443", WAN, 443, WALL),
    *_https(
        WALL,
        "minio.homeofanton.com",
        "swarm.homeofanton.com",
        "secrets.homeofanton.com",
        "argo.homeofanton.com",
        "kdash.homeofanton.com",
        "terminal.homeofanton.com",
        "ssh.homeofanton.com",
        "unraid.homeofanton.com",
        "grafana.homeofanton.com",
        "sonar.homeofanton.com",
        "temporal.homeofanton.com",
        "board.homeofanton.com",
        "chat.homeofanton.com",
        "claw.homeofanton.com",
        "mcp.homeofanton.com",
        "llm.homeofanton.com",
        "hooks.homeofanton.com",
        "media.homeofanton.com",
        "auth.homeofanton.com",
        "ibkr.homeofanton.com",
        "qt.homeofanton.com",
        "qt-admin.homeofanton.com",
        "llm.dev.homeofanton.com",
        "chat.dev.homeofanton.com",
    ),
    *_https(
        OPEN,
        "agenticore.homeofanton.com",
        "agentibridge.homeofanton.com",
        "email.homeofanton.com",
        "langfuse.homeofanton.com",
        "voice.homeofanton.com",
        "ntfy.homeofanton.com",
    ),
)

Connect = Callable[[str, int], str]
Request = Callable[[Target], tuple[int, str]]


def connect(host: str, port: int) -> str:
    try:
        addresses = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror:
        return "no-dns"
    try:
        with socket.create_connection((str(addresses[0][4][0]), port), timeout=SECONDS):
            return "connected"
    except TimeoutError:
        return "timeout"
    except OSError as error:
        return type(error).__name__


def request(target: Target) -> tuple[int, str]:
    if target.expect == S3_DENIED:
        conn = http.client.HTTPConnection(target.host, target.port, timeout=SECONDS)
    else:
        conn = http.client.HTTPSConnection(
            target.host, target.port, timeout=SECONDS, context=ssl.create_default_context()
        )
    try:
        conn.request("GET", "/", headers={"User-Agent": "runner-reachability"})
        response = conn.getresponse()
        return response.status, urlsplit(response.getheader("Location") or "").hostname or ""
    finally:
        conn.close()


def judge(target: Target, answer: tuple[int, str]) -> Outcome:
    status, location = answer
    observed = f"HTTP {status}" + (f" -> {location}" if location else "")
    if target.expect == OPEN:
        return Outcome("INFO", observed)
    if target.expect == S3_DENIED:
        return Outcome("PASS" if status == 403 else "FAIL", observed)
    walled = status in (401, 403) or (300 <= status < 400 and location.endswith(ACCESS_LOGIN))
    return Outcome("PASS" if walled else "FAIL", observed)


def probe(target: Target, reach: Connect = connect, ask: Request = request) -> Outcome:
    reached = reach(target.host, target.port)
    if reached == "connected" and target.expect != BLOCKED:
        try:
            return judge(target, ask(target))
        except ssl.SSLCertVerificationError as error:
            return Outcome("INFO" if target.expect == OPEN else "FAIL", type(error).__name__)
        except (OSError, http.client.HTTPException) as error:
            reached = type(error).__name__
    if reached == "connected":
        return Outcome("FAIL", reached)
    return Outcome("INFO" if target.expect == OPEN else "PASS", f"unreachable ({reached})")


def on_pool(pool: str, runner_name: str, environment: str) -> bool:
    rest = runner_name.removeprefix(f"{pool}-")
    longer = [other.removeprefix(f"{pool}-") for other in POOLS if other.startswith(f"{pool}-")]
    return environment == "self-hosted" and rest != runner_name and not any(rest.startswith(f"{o}-") for o in longer)


def run(pool: str, targets: Iterable[Target], reach: Connect = connect, ask: Request = request) -> int:
    failed = 0
    for target in targets:
        if pool not in target.pools:
            continue
        outcome = probe(target, reach, ask)
        failed += outcome.verdict == "FAIL"
        print(f"{outcome.verdict} {target.name} {target.host}:{target.port} expect={target.expect} {outcome.observed}")
    print(f"{pool}: {failed} protected endpoints reachable without authentication")
    return int(bool(failed))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="prove a public runner reaches no protected endpoint")
    parser.add_argument("--pool", choices=POOLS, required=True)
    args = parser.parse_args(argv)
    runner = os.environ.get("RUNNER_NAME", "")
    if not on_pool(args.pool, runner, os.environ.get("RUNNER_ENVIRONMENT", "")):
        print(f"::error::runner {runner!r} is not a self-hosted {args.pool} runner, so nothing is proven")
        return 1
    print(f"runner {runner} on {args.pool}")
    return run(args.pool, TARGETS)


if __name__ == "__main__":
    sys.exit(main())
