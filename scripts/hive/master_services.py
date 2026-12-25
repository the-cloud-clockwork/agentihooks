"""Restore the services a master needs at a worker start, for the launcher of a master only.

The chart names the services and the start script passes the names as arguments, so no file a worker writes can ask
for them. The inputs come from the pod's own references, and a problem names an input and never its value.
"""

import argparse
import os
import shlex
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from scripts import aicode_tokens, gws_credentials, master_claude_login, openbao_kv
from scripts.hive import config_probes
from scripts.scheduler.process_timer import wait

OPENBAO, GWS, LOGIN = "openbao", "gws", "claude-login"
INPUTS = (openbao_kv.URL_ENV, openbao_kv.TOKEN_ENV)
SERVICES_ENV = "HIVE_MASTER_SERVICES"
LANE_ENV = "AGENTIHOOKS_SWARM_LANE"
MASTER_LANE = "master"
RETRY_SECONDS = 60.0


def _folder(environ: Mapping[str, str]) -> Path:
    home = environ.get("AGENTIHOOKS_HOME") or Path(environ.get("HOME") or Path.home()) / ".agentihooks"
    return Path(home) / "master-services"


def access_file(environ: Mapping[str, str]) -> Path:
    """The file a master's launcher sources; its folder keeps it out of the env files every agent loads."""
    return _folder(environ) / "access.env"


def _marker(environ: Mapping[str, str]) -> Path:
    return _folder(environ) / "pending"


def pending(environ: Mapping[str, str]) -> bool:
    """Whether a declared master service is not restored yet."""
    return _marker(environ).is_file()


def source_line(environ: Mapping[str, str]) -> str:
    """The launcher line that loads the restored access; empty for every lane but the master's."""
    if environ.get(LANE_ENV) != MASTER_LANE:
        return ""
    path = shlex.quote(str(access_file(environ)))
    return f"if [ -r {path} ]; then set -a; . {path}; set +a; fi\n"


def asks_hub(environ: Mapping[str, str]) -> bool:
    """Whether this hive declares gws, so its masters ask the hub for the Google sign in and nobody else has one."""
    return GWS in environ.get(SERVICES_ENV, "").split()


def holder(environ: Mapping[str, str]) -> list[str]:
    """The command a master's session runs under where masters ask the hub; empty for every other launch."""
    if environ.get(LANE_ENV) != MASTER_LANE or not asks_hub(environ):
        return []
    return [sys.executable, "-P", "-m", "scripts.hive.master_google", "session", "--"]


def _openbao_problem(environ: Mapping[str, str]) -> str:
    absent = [name for name in INPUTS if not environ.get(name)]
    if absent:
        return f"{', '.join(absent)} {'is' if len(absent) == 1 else 'are'} missing"
    try:
        states = config_probes.openbao(environ)
    except ValueError:
        states = []
    if "lookup=ok" in states:
        return ""
    answer = "refused" if "lookup=refused" in states else "unreachable"
    return f"OpenBao is {answer} with the given {' and '.join(INPUTS)}"


def _gws_problem(environ: Mapping[str, str], home: Path) -> str:
    """Delete the shared sign in and a kept program that hides the image's wrapper; each master asks the hub for its
    own sign in, which needs only the OpenBao address here."""
    gws_credentials.remove(home)
    (home / ".local" / "bin" / "gws").unlink(missing_ok=True)
    return "" if environ.get(openbao_kv.URL_ENV) else f"{openbao_kv.URL_ENV} is missing"


def _login_problem(environ: Mapping[str, str], openbao: str) -> str:
    problem = master_claude_login.unusable() or openbao
    if problem:
        return problem
    bao = openbao_kv.from_env(environ)
    if any(master_claude_login.stored(bao, number).get("grant") for number in master_claude_login.numbers()):
        return ""
    return f"no stored login in the OpenBao record {master_claude_login.CREDS} or its numbered slots"


def _write_access(services: Sequence[str], environ: Mapping[str, str], openbao: str) -> str:
    names = INPUTS if OPENBAO in services and not openbao else INPUTS[:1] if GWS in services else ()
    lines = [f"{name}={shlex.quote(environ[name])}\n" for name in names if environ.get(name)]
    _folder(environ).chmod(0o700)
    aicode_tokens.atomic_write(access_file(environ), "".join(lines).encode(), 0o600)
    return ""


def _attempt(step: Callable[[], str]) -> str:
    """The step's problem; a file or process error is one too, so the next try still runs."""
    try:
        return step()
    except OSError as exc:
        return f"{type(exc).__name__}: {exc.strerror}"


def restore(services: Sequence[str], environ: Mapping[str, str], home: Path) -> list[str]:
    """Restore each declared service and return one line per service that is not restored."""
    if not services:
        access_file(environ).unlink(missing_ok=True)
        _marker(environ).unlink(missing_ok=True)
        return []
    _folder(environ).mkdir(parents=True, exist_ok=True)
    _marker(environ).touch()
    openbao = _openbao_problem(environ)
    steps: dict[str, Callable[[], str]] = {
        OPENBAO: lambda: openbao,
        GWS: lambda: _gws_problem(environ, home),
        LOGIN: lambda: _login_problem(environ, openbao),
    }
    found = {
        "access file": _attempt(lambda: _write_access(services, environ, openbao)),
        **{service: _attempt(steps.get(service, lambda: "not a master service")) for service in services},
    }
    problems = [f"{name}: {problem}" for name, problem in found.items() if problem]
    if not problems:
        _marker(environ).unlink()
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m scripts.hive.master_services", description=__doc__)
    parser.add_argument("--retry", action="store_true", help="wait and try again until every service is restored")
    parser.add_argument("services", nargs="*")
    args = parser.parse_args(argv)
    services: list[str] = args.services
    reported: list[str] = []
    while True:
        if args.retry:
            wait(RETRY_SECONDS)
        problems = restore(services, os.environ, Path.home())
        if problems and problems != reported:
            print("\n".join(problems), file=sys.stderr, flush=True)
        reported = problems
        if not problems or not args.retry:
            break
    if services and not problems:
        print(f"master services restored: {', '.join(services)}", flush=True)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
