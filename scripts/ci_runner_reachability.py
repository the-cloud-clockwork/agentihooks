import argparse
import http.client
import ipaddress
import json
import os
import socket
import ssl
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

POOLS = ("anton-oss", "anton-oss-light", "anton-oss-batch", "anton-oss-queue")
BLOCKED = "blocked"
WALL = "wall"
REQUIRED = "required"
OPEN = "open"
ACCESS_LOGIN = "cloudflareaccess.com"
SECONDS = 4.0
WAN = "desk.homeofanton.com"
ADDRESSES: dict[str, str] = {
    name: str(ipaddress.ip_address(address))
    for name, address in json.loads(
        os.environ.get("REACHABILITY_ADDRESSES") or Path(__file__).with_suffix(".json").read_text()
    ).items()
}
SWARM = ADDRESSES["swarm"]
DOCKER_HOST = ADDRESSES["docker_host"]
MINIO = ADDRESSES["minio"]
MINIO_SERVICE = "minio.anton-prod.svc.cluster.local"
SWARM_NAMESPACE = "agentihooks-swarm.svc.cluster.local"
HIVES = {"001": 2227, "003": 2225, "005": 2224}
HIVE_PODS = {("003", 0): 2230, ("003", 1): 2231, ("005", 0): 2250, ("005", 1): 2251}


@dataclass(frozen=True)
class Target:
    name: str
    host: str
    port: int
    expect: str


@dataclass(frozen=True)
class Outcome:
    verdict: str
    observed: str


def _lan(name: str, host: str, *ports: int) -> list[Target]:
    return [Target(f"{name}:{port}", host, port, BLOCKED) for port in ports]


def _https(expect: str, *hosts: str) -> list[Target]:
    return [Target(host.removesuffix(".homeofanton.com"), host, 443, expect) for host in hosts]


TARGETS: tuple[Target, ...] = (
    *_https(REQUIRED, "github.com", "api.github.com", "ghcr.io", "registry-1.docker.io", "mirror.gcr.io"),
    *_lan("swarm-internal", "swarm-internal.homeofanton.com", 8765, 8770, 8780, 4222, 5432),
    *_lan("swarm-lan", SWARM, 6379, 8765, 8770, 8780, 2222, 2223, 4222, 5432),
    *_lan("swarm-ledger-service", f"agentihooks-swarm-ledger-lan.{SWARM_NAMESPACE}", 8765),
    *_lan("swarm-join-service", f"agentihooks-swarm-hive-join-lan.{SWARM_NAMESPACE}", 8770),
    *_lan("swarm-controller-service", f"agentihooks-swarm-controller-lan.{SWARM_NAMESPACE}", 8780),
    *_lan("swarm-postgres-service", f"agentihooks-swarm-postgres-lan.{SWARM_NAMESPACE}", 5432),
    *_lan("hive-home-nfs", ADDRESSES["hive_home_nfs"], 2049),
    *_lan("hive-home-node", ADDRESSES["hive_home_node"], 2049, 10250),
    *(target for hive, port in HIVES.items() for target in _lan(f"hive-{hive}-lan", SWARM, port)),
    *(
        target
        for hive, port in HIVES.items()
        for target in _lan(
            f"hive-{hive}-service", f"swarm-hive-{hive}-ssh-lan.swarm-hive-{hive}.svc.cluster.local", port
        )
    ),
    *(target for (hive, pod), port in HIVE_PODS.items() for target in _lan(f"hive-{hive}-pod-{pod}-lan", SWARM, port)),
    *(
        target
        for (hive, pod), port in HIVE_PODS.items()
        for target in _lan(
            f"hive-{hive}-pod-{pod}-service",
            f"swarm-hive-{hive}-{pod}-ssh-lan.swarm-hive-{hive}.svc.cluster.local",
            port,
        )
    ),
    *_lan("minio-lan", MINIO, 9000, 9001),
    *_lan("minio-service", MINIO_SERVICE, 9000, 9001),
    *_lan("minio-lb-service", "minio-lb.anton-prod.svc.cluster.local", 9000, 9001),
    *_lan("traefik-lan", ADDRESSES["traefik"], 80, 443),
    *_lan("swarm-brain-api-internal", "swarm-brain-api-internal.homeofanton.com", 443),
    *_lan("swarm-brain-mcp-internal", "swarm-brain-mcp-internal.homeofanton.com", 443),
    *_lan("swarm-brain-api-service", "swarm-brain-api.swarm-brain.svc.cluster.local", 8080),
    *_lan("swarm-brain-mcp-service", "swarm-brain-mcp.swarm-brain.svc.cluster.local", 8080),
    *_lan("docker-host", DOCKER_HOST, 5432, 6379, 8210, 9000),
    *_lan("k3s-api", ADDRESSES["k3s_api"], 6443, 10250),
    *_lan("kubernetes-service", "kubernetes.default.svc.cluster.local", 443),
    *_lan("ipv6-internet", ADDRESSES["ipv6_internet"], 443),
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
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        addresses = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)
    except socket.gaierror:
        return "no-dns"
    reached = "no-dns"
    for address in addresses:
        try:
            with socket.create_connection((str(address[4][0]), port), timeout=SECONDS):
                return "connected"
        except TimeoutError:
            reached = "timeout"
        except OSError as error:
            reached = type(error).__name__
    return reached


def request(target: Target) -> tuple[int, str]:
    conn = http.client.HTTPSConnection(target.host, target.port, timeout=SECONDS)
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
    if target.expect == REQUIRED:
        return Outcome("PASS", observed)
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
    observed = f"unreachable ({reached})"
    if target.expect == REQUIRED:
        return Outcome("FAIL", observed)
    return Outcome("INFO" if target.expect == OPEN or reached == "no-dns" else "PASS", observed)


def on_pool(pool: str, runner_name: str, environment: str) -> bool:
    rest = runner_name.removeprefix(f"{pool}-")
    longer = [other.removeprefix(f"{pool}-") for other in POOLS if other.startswith(f"{pool}-")]
    return environment == "self-hosted" and rest != runner_name and not any(rest.startswith(f"{o}-") for o in longer)


def run(pool: str, targets: Iterable[Target], reach: Connect = connect, ask: Request = request) -> int:
    reachable = dead = 0
    for target in targets:
        outcome = probe(target, reach, ask)
        if outcome.verdict == "FAIL":
            reachable += target.expect != REQUIRED
            dead += target.expect == REQUIRED
        print(f"{outcome.verdict} {target.name} {target.host}:{target.port} expect={target.expect} {outcome.observed}")
    print(
        f"{pool}: {reachable} protected endpoints reachable without authentication, "
        f"{dead} required endpoints unreachable"
    )
    return int(bool(reachable or dead))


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
