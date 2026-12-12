"""`agentihooks access env`: export lines for the credentials workstation agents read from OpenBao.

The Cloudflare Access service token in front of the hosted ledger and gateway, and the instruction register key from
the record the cluster reads it from, unless the environment already holds that key. Values are printed for a shell to
evaluate, never written anywhere. A record that is missing or lacks a field exports nothing; an unreachable OpenBao is
asked once, so a launch waits at most one timeout.
"""

import os
import shlex
import sys
from collections.abc import Callable, Mapping
from http.client import HTTPResponse
from typing import Any, cast
from urllib.request import Request, urlopen

from scripts import openbao_kv

PATH_ENV = "AGENTIHOOKS_ACCESS_TOKEN_PATH"
DEFAULT_PATH = "cloudflare-access-service-token"
NAMES = ("SWARM_ACCESS_CLIENT_ID", "SWARM_ACCESS_CLIENT_SECRET")
INSTRUCTION_KEY = "AGENTIHOOKS_INSTRUCTION_REGISTER_KEY"
INSTRUCTION_PATH = "k8s/gateway-tools"
INSTRUCTION_FIELD = "LITELLM_KEY"
TIMEOUT_S = 3
USAGE = "usage: agentihooks access env"


def _opener(request: Request | str, timeout: float) -> HTTPResponse:
    return urlopen(request, timeout=min(timeout, TIMEOUT_S))


def _wanted(environ: Mapping[str, str]) -> list[tuple[str, dict[str, str]]]:
    wanted = [(environ.get(PATH_ENV) or DEFAULT_PATH, {name: name.replace("SWARM_", "CF_") for name in NAMES})]
    if not environ.get(INSTRUCTION_KEY):
        wanted.append((INSTRUCTION_PATH, {INSTRUCTION_KEY: INSTRUCTION_FIELD}))
    return wanted


def values(environ: Mapping[str, str], opener: Callable[..., Any] = _opener) -> dict[str, str]:
    bao = cast(
        "Callable[[Mapping[str, str], Callable[[Request, float], HTTPResponse]], openbao_kv.OpenBao | None]",
        openbao_kv.from_env,
    )(environ, opener)
    if bao is None:
        return {}
    found: dict[str, str] = {}
    for path, fields in _wanted(environ):
        try:
            record, _ = openbao_kv.read(bao, path)
        except openbao_kv.OpenBaoError as exc:
            print(f"agentihooks access: {exc}", file=sys.stderr)
            if exc.status == 0:
                break
            continue
        picked = {
            name: value for name, field in fields.items() if isinstance(value := record.get(field), str) and value
        }
        if len(picked) == len(fields):
            found.update(picked)
    return found


def main(argv: list[str]) -> int:
    if argv != ["env"]:
        print(USAGE, file=sys.stderr)
        return 2
    found = values(os.environ)
    sys.stdout.write("".join(f"export {name}={shlex.quote(value)}\n" for name, value in sorted(found.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
