"""The stack step of agentihooks swarm init: bring up the local swarm stack with Docker Compose and print next steps.

It never creates or starts a swarm; swarm init creates it after this step and the operator starts it.
"""

import argparse
import json
import os
import shutil
import subprocess
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TextIO

from scripts.events.config import OPENBAO_SCHEME, STORE_ENV
from scripts.swarm.stack_env import (
    BIND,
    BUS_CREDENTIALS,
    DATABASE_URL,
    client_env,
    own_database,
    read_env,
    session_database,
    settings,
    write_private,
)

PROJECT = "agentihooks-swarm"
BUNDLED = Path(__file__).with_name("stack")
SERVICES = ("nats", "swarm", "api", "controller")
HOST = "deploy/compose/host.yaml"
ADOPTION = "deploy/compose/adopt.yaml"
BUS_LOGIN = "deploy/compose/bus-login.yaml"
TAILNET = "deploy/compose/tailnet.yaml"
REDIS_URL = "AGENTIHOOKS_SWARM_REDIS_URL"
ON_REDIS = "this {what} keeps its keys in Redis, which the stack no longer starts"
MOVE = (
    "move them into the stack's NATS with release 2.17.1581, the last one that carries the move command, as "
    "docs/getting-started/compose-quick-start.md says, drop {settings}, {again}"
)
PREPARED_CLIENT = "swarm-client.env"
LEDGER_PORT = 8765
AGAIN = "then run agentihooks swarm init again"
OUTPUT_LINES = 10
DOCKER_CHECKS = (
    (
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        "the Docker daemon is not reachable",
        f"start Docker, or add your user to the docker group, {AGAIN}",
    ),
    (
        ["docker", "compose", "version", "--short"],
        "the Docker Compose plugin is missing",
        f"install Docker Compose v2, the docker compose plugin, {AGAIN}",
    ),
)
FIXES = {
    "nats": "read its logs; if port {SWARM_NATS_PORT} is in use, set SWARM_NATS_PORT in {env} to a free port; NATS "
    "keeps the swarm's keys on the nats-data volume, so free space there and never remove it, {again}",
    "swarm": "read its logs; the ledger server needs NATS healthy, and if port {SWARM_PORT} is in use, "
    "set SWARM_PORT in {env} to a free port, {again}",
    "api": "read its logs; the write API starts once NATS is healthy, so fix that first, {again}",
    "adopted": "read its logs; the adopted ledger server serves port {SWARM_PORT} on the host network, "
    "so stop the legacy ledger container by its id first, {again}",
    "controller": "read its logs; the controller starts once NATS and the ledger server are healthy "
    "and then holds a lease, so fix those first, {again}",
}
COLOURS = {"ready": "1;32", "failed": "1;31", "link": "36"}

Run = Callable[..., subprocess.CompletedProcess]
Paint = Callable[[str, str], str]


def parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentihooks swarm init", description=__doc__)
    parser.add_argument("--timeout", type=int, default=300, help="seconds to wait for every service to be healthy")
    parser.add_argument(
        "--adopt",
        action="store_true",
        help="serve the existing shared ledger folder as this user from the stack, on the default ledger port, "
        "and keep doing so on every later run",
    )
    parser.add_argument(
        "--no-start",
        action="store_true",
        help="write the stack files and settings, adoption included, without starting any service",
    )
    return parser


def stack_home(environ: Mapping[str, str]) -> Path:
    return Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks") / "swarm-stack"


def painter(stream: TextIO, environ: Mapping[str, str]) -> Paint:
    if environ.get("NO_COLOR") or not stream.isatty():
        return lambda text, kind: text
    return lambda text, kind: f"\033[{COLOURS[kind]}m{text}\033[0m"


def docker_problem(run: Run) -> tuple[str, str] | None:
    if shutil.which("docker") is None:
        return "Docker is not installed", f"install Docker Engine with the Compose plugin, {AGAIN}"
    for argv, problem, fix in DOCKER_CHECKS:
        if run(argv, capture_output=True, text=True).returncode:
            return problem, fix
    return None


def materialize(home: Path) -> None:
    for source in BUNDLED.rglob("*"):
        if source.is_file():
            target = home / source.relative_to(BUNDLED)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    (home / "deploy" / "compose" / "tls").mkdir(exist_ok=True)


def names_redis(home: Path, environ: Mapping[str, str]) -> bool:
    """Whether the stack's settings name a Redis, or the shell or the client file does with no records store chosen."""
    chosen = (environ, read_env(home.parent / PREPARED_CLIENT))
    return bool(read_env(home / ".env").get(REDIS_URL)) or any(
        named.get(REDIS_URL) and named.get(STORE_ENV) != "records" for named in chosen
    )


def adopt(env_file: Path, environ: Mapping[str, str]) -> None:
    """Record the shared ledger folder, its user and its code for the stack."""
    from scripts.swarm_ledger.server_compose import ROOT

    values = read_env(env_file)
    values.update(
        {
            "SWARM_ADOPT_LEDGER_DIR": str(
                Path(environ.get("LEDGER_DIR") or Path.home() / "development-ledger").expanduser()
            ),
            "SWARM_ADOPT_HOME": str(Path.home()),
            "SWARM_ADOPT_UID": str(os.getuid()),
            "SWARM_ADOPT_GID": str(os.getgid()),
            "SWARM_ADOPT_CODE": str(ROOT),
            "SWARM_PORT": str(LEDGER_PORT),
        }
    )
    values.update(session_database(values, environ))
    env_file.parent.mkdir(parents=True, exist_ok=True)
    write_private(env_file, "".join(f"{key}={value}\n" for key, value in values.items()))


def project(home: Path) -> str:
    return read_env(home / ".env").get("SWARM_COMPOSE_PROJECT") or PROJECT


def logs(home: Path) -> str:
    return f"docker compose --project-name {project(home)} logs"


def compose(home: Path, *args: str) -> list[str]:
    """A Compose command of the stack. Compose ranks a shell value above the stack's settings, so the command drops the
    session's database when the stack brings its own."""
    values = read_env(home / ".env")
    chosen = ((ADOPTION, "SWARM_ADOPT_LEDGER_DIR"), (BUS_LOGIN, BUS_CREDENTIALS))
    names = [HOST, *(overlay for overlay, setting in chosen if values.get(setting))]
    overlays = [flag for name in names for flag in ("--file", str(home / name))]
    from scripts.swarm_ledger import hosted_probe

    if values.get("SWARM_ADOPT_LEDGER_DIR") and not hosted_probe.address(os.environ):
        overlays.extend(["--profile", "standalone-ledger"])
    return [
        *(["env", "-u", DATABASE_URL] if own_database(values) else []),
        "docker",
        "compose",
        "--project-name",
        project(home),
        "--project-directory",
        str(home),
        "--file",
        str(home / "compose.yaml"),
        *overlays,
        "--env-file",
        str(home / ".env"),
        *args,
    ]


def health(run: Run, home: Path) -> tuple[dict[str, str], str]:
    listing = run(compose(home, "ps", "--all", "--format", "json"), capture_output=True, text=True)
    if listing.returncode:
        return {}, listing.stderr
    text = listing.stdout.strip()
    rows = json.loads(text) if text.startswith("[") else [json.loads(line) for line in text.splitlines() if line]
    return {row["Service"]: row.get("Health") or row["State"] for row in rows}, ""


def page_problem(base: str, opener: Callable) -> str | None:
    for route, mark in (("/healthz", b""), ("/", b"<title>HOME</title>")):
        try:
            with opener(base + route, timeout=5) as response:
                body = response.read()
        except OSError as exc:
            return f"{base}{route} did not answer ({exc})"
        if mark not in body:
            return f"{base}{route} did not serve the ledger home page"
    return None


def failed(out: TextIO, paint: Paint, problem: str, fix: str, command: str = "") -> None:
    print(paint(f"Swarm stack not ready: {problem}.", "failed"), file=out)
    print(f"  Fix: {fix}.", file=out)
    if command:
        print(f"  Logs: {command}", file=out)


def ready(out: TextIO, paint: Paint, home: Path, base: str, name: str) -> None:
    print(paint("Swarm stack ready: nats, swarm, api and controller are healthy.", "ready"), file=out)
    print("Next steps:", file=out)
    print(f"  1. Open the ledger: {paint(base + '/', 'link')}", file=out)
    print(f"  2. Point this shell at the stack: set -a; . {home / 'client.env'}; set +a", file=out)
    print(f"  3. Start the swarm only when you want it: agentihooks swarm {name} start", file=out)
    print("Running agentihooks swarm init again is safe: it keeps the password, the ports and the data.", file=out)


def apply(home: Path, timeout: int) -> list[str]:
    """The command that leaves only declared services running. An adopted stack also reads the overlay of the tailnet
    fronts, or Compose would remove them as undeclared. Compose fills in the overlay's address even though the inactive
    profile starts neither front, so the command names a stand in."""
    up = ("up", "--detach", "--no-build", "--remove-orphans", "--wait", "--wait-timeout", str(timeout))
    if not read_env(home / ".env").get("SWARM_ADOPT_LEDGER_DIR"):
        return compose(home, *up)
    fronts = home / TAILNET
    unstarted = ("SWARM_TAILNET_IP=not-started", f"SWARM_TAILNET_ASSETS={fronts.parent}")
    return ["env", *unstarted, *compose(home, "--file", str(fronts), *up)]


def start(run: Run, home: Path, timeout: int, out: TextIO) -> list[tuple[str, str]]:
    print("Starting the swarm stack; the first run pulls its images.", file=out)
    result = run(apply(home, timeout), capture_output=True, text=True)
    found, failure = health(run, home)
    absent = "in an unknown state" if failure else "not created"
    sick = [(service, found.get(service, absent)) for service in SERVICES if found.get(service) != "healthy"]
    said = [line for part in (result.stderr, failure) for line in part.strip().splitlines()]
    if sick and said:
        print("docker compose said:", file=out)
        for line in said[-OUTPUT_LINES:]:
            print(f"  {line}", file=out)
    return sick


def init(argv: list[str], environ: Mapping[str, str], run: Run, opener: Callable, out: TextIO, name: str) -> int:
    args = parser().parse_args(argv)
    paint = painter(out, environ)
    from scripts.swarm_ledger import hosted_probe

    if hosted := hosted_probe.address(environ):
        print(f"Using hosted ledger: {hosted}/{name}", file=out)
        return 0
    if problem := docker_problem(run):
        failed(out, paint, *problem)
        return 1
    home = stack_home(environ)
    if read_env(home / ".env").get("SWARM_REDIS_PASSWORD"):
        dropped = f"every SWARM_REDIS line from {home / '.env'}"
        failed(out, paint, ON_REDIS.format(what="stack"), MOVE.format(settings=dropped, again=AGAIN))
        return 1
    if names_redis(home, environ):
        dropped = f"{REDIS_URL} from this shell, {home / '.env'} and {home.parent / PREPARED_CLIENT}"
        failed(out, paint, ON_REDIS.format(what="host"), MOVE.format(settings=dropped, again=AGAIN))
        return 1
    login = read_env(home / ".env").get(BUS_CREDENTIALS)
    if login and not login.startswith(OPENBAO_SCHEME):
        fix = f"write {BUS_CREDENTIALS}={OPENBAO_SCHEME}<record> in {home / '.env'}, {AGAIN}"
        failed(out, paint, f"{BUS_CREDENTIALS} is not the name of an OpenBao record", fix)
        return 1
    if args.adopt:
        adopt(home / ".env", environ)
    materialize(home)
    values = settings(home / ".env", environ)
    write_private(home / "client.env", client_env(values))
    if args.no_start:
        print(f"Swarm stack settings written to {home}; no service was started.", file=out)
        return 0
    if sick := start(run, home, args.timeout, out):
        for service, state in sick:
            adopted = service == "swarm" and values.get("SWARM_ADOPT_LEDGER_DIR")
            fix = FIXES["adopted" if adopted else service].format(env=home / ".env", again=AGAIN, **values)
            failed(out, paint, f"{service} is {state}", fix, f"{logs(home)} {service}")
        return 1
    base = urllib.parse.urlunsplit(("http", f"{BIND}:{values['SWARM_PORT']}", "", "", ""))
    if problem := page_problem(base, opener):
        fix = f"{problem}; read the ledger logs with {logs(home)} swarm, {AGAIN}"
        failed(out, paint, "the ledger page does not answer", fix)
        return 1
    ready(out, paint, home, base, name)
    return 0
