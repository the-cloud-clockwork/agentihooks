import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from hooks.context.account_sessions import CODEX_TOKEN_PREFIX, INTERNAL_RUN
from scripts import aicode_tokens, codex_router, openbao_kv, openbao_step, term_colors
from scripts.openbao_step import Console, StoreRefused
from scripts.routing import envs

REFRESH_FLAG = aicode_tokens.REFRESH_FLAG
REFRESH_PREFIX = "AH_CX_REFRESH_"
PROG = "agentihooks codex login"
FILE_STORE = ["-c", 'cli_auth_credentials_store="file"']
UNKNOWN = "unknown"
EXPIRY_FORMAT = "%Y-%m-%d %H:%M UTC"
DESCRIBE = "{name} written to {rc}\n  workspace {workspace}, plan {plan}\n  expires {expires}\nrun: source {rc}"
STEP_SIGN_IN = "Step 1/3: sign in to the account in the browser"
STEP_BLOCK = "Step 2/3: writing the token block"
STEP_STORE = "Step 3/3: storing them in OpenBao"
AUTH = "auth.json"
STAGE = "codex-sign-in-"
ONE = "name one of EMAIL, --slot N, --list and --remove N"
NO_TOKEN = "the sign in left no access token; the saved login is unchanged"
IN_SLOT = "slot {number}: agentihooks codex --slot {number}"
NO_SLOT = "every Codex slot is taken; the account is in the pool only"


def homes() -> Path:
    return Path.home() / ".agentihooks" / "codex"


def _fail(message: str) -> None:
    print(term_colors.red(f"{PROG}: {message}"), file=sys.stderr)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG)
    parser.add_argument("slug", nargs="?", metavar="EMAIL")
    parser.add_argument("--slot", type=int, metavar="N", help="Sign in to login slot N")
    parser.add_argument("--list", action="store_true", help="Show the login slots")
    parser.add_argument("--remove", type=int, metavar="N", help="Empty login slot N")
    parser.add_argument("--device-auth", action="store_true")
    store = parser.add_mutually_exclusive_group()
    store.add_argument("--openbao", action="store_true", default=None)
    store.add_argument("--no-openbao", dest="openbao", action="store_false")
    return parser


def _codex_login(home: Path, device_auth: bool, environ: Mapping[str, str], run: Callable[..., Any]) -> int:
    child = {**envs.codex_subscription_child(environ), "CODEX_HOME": str(home), INTERNAL_RUN: "1"}
    argv = [shutil.which("codex") or "codex", "login", *(["--device-auth"] if device_auth else []), *FILE_STORE]
    try:
        return cast(int, run(argv, env=child).returncode)
    except OSError as exc:
        _fail(f"cannot run codex: {exc.strerror or exc}")
        return 1


def _tokens(home: Path, name: str = "auth.json") -> dict[str, Any]:
    try:
        tokens = json.loads((home / name).read_bytes()).get("tokens")
    except (OSError, ValueError, AttributeError):
        return {}
    return cast(dict[str, Any], tokens) if isinstance(tokens, dict) else {}


def _sign_in(
    stage: Path, device_auth: bool, environ: Mapping[str, str], run: Callable[..., Any]
) -> tuple[int, dict[str, Any]]:
    print(term_colors.blue(STEP_SIGN_IN))
    code = _codex_login(stage, device_auth, environ, run)
    tokens = {} if code else _tokens(stage)
    if not code and not tokens.get("access_token"):
        _fail(NO_TOKEN)
        code = 1
    return code, tokens


def _keep(stage: Path, name: str, access: str, old: tuple[str, ...]) -> None:
    """Put a finished sign in where its account is kept, while no refresh holds the renewal key it replaces."""
    from scripts import codex_refresh

    home, rc = homes() / name, aicode_tokens.rc_file()
    with codex_refresh.exclusive(wait=True):
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        home.chmod(0o700)
        (stage / AUTH).chmod(0o600)
        (stage / AUTH).replace(home / AUTH)
        print(term_colors.blue(STEP_BLOCK))
        entries = {f"{CODEX_TOKEN_PREFIX}{name}": access, REFRESH_FLAG: "true"}
        aicode_tokens.write_rc(rc, entries, _names(CODEX_TOKEN_PREFIX, old))


def _publish(bao: openbao_kv.OpenBao, name: str, old: tuple[str, ...], environ: Mapping[str, str]) -> int:
    """Store the pair the account's folder holds now, which a refresh may have renewed since the sign in."""
    from scripts import codex_refresh

    print(term_colors.blue(STEP_STORE))
    stale = _names(CODEX_TOKEN_PREFIX, old) + _names(REFRESH_PREFIX, old)
    with codex_refresh.exclusive(wait=True):
        tokens = _tokens(homes() / name)
        entries = {f"{CODEX_TOKEN_PREFIX}{name}": tokens["access_token"]}
        if tokens.get("refresh_token"):
            entries[f"{REFRESH_PREFIX}{name}"] = tokens["refresh_token"]
        return openbao_step.store(bao, openbao_kv.codex_creds(environ), entries, stale)


def _names(prefix: str, slugs: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f"{prefix}{slug}" for slug in slugs)


def _replaced(given: str | None, name: str) -> tuple[str, ...]:
    return () if given in (None, name) else (str(given),)


def _describe(slug: str, access: str, rc: Path) -> None:
    claims = cast(dict[str, Any], cast("Callable[..., Any]", codex_router._claims)(access))
    auth = claims.get(codex_router.OPENAI_AUTH_CLAIM) or cast(dict[str, Any], {})
    exp = claims.get("exp")
    print(
        DESCRIBE.format(
            name=f"{CODEX_TOKEN_PREFIX}{slug}",
            rc=rc,
            workspace=cast("Callable[..., Any]", codex_router._chatgpt_account_id)(claims) or UNKNOWN,
            plan=auth.get("chatgpt_plan_type") or UNKNOWN,
            expires=time.strftime(EXPIRY_FORMAT, time.gmtime(exp)) if isinstance(exp, int) else UNKNOWN,
        )
    )


def _account(
    options: argparse.Namespace,
    environ: Mapping[str, str],
    run: Callable[..., Any],
    console: Console,
    opener: Callable[..., Any] | None,
) -> int:
    from scripts import codex_slots

    slug = ""
    if options.slot is None:
        print(term_colors.blue(aicode_tokens.SLUG_NOTE.format(prefix=CODEX_TOKEN_PREFIX)))
        slug = aicode_tokens.slug(options.slug)
    else:
        codex_slots.checked(str(options.slot))
    codex_slots.filled(environ, run, refresh=False)
    homes().parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=STAGE, dir=homes().parent))
    try:
        code, tokens = _sign_in(stage, options.device_auth, environ, run)
        if code:
            return code
        access = tokens["access_token"]
        name, place = codex_slots.settle(
            slug, options.slot, tokens, environ, lambda name: _keep(stage, name, access, _replaced(options.slug, name))
        )
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    _describe(name, access, aicode_tokens.rc_file())
    print(IN_SLOT.format(number=place) if place else NO_SLOT)
    bao = cast("Callable[..., Any]", openbao_step.target)(options.openbao, environ, console, opener)
    return 0 if bao is None else _publish(bao, name, _replaced(options.slug, name), environ)


def main(
    args: list[str],
    environ: Mapping[str, str] | None = None,
    run: Callable[..., Any] = subprocess.run,
    console: Console | None = None,
    opener: Callable[..., Any] | None = None,
) -> int:
    from scripts import codex_slots

    environ = os.environ if environ is None else environ
    parser = _parser()
    options = parser.parse_args(args)
    if [options.slug is None, options.slot is None, not options.list, options.remove is None].count(False) != 1:
        parser.error(ONE)
    try:
        if options.list:
            return codex_slots.listing(environ, run)
        if options.remove is not None:
            return codex_slots.remove(options.remove)
        return _account(options, environ, run, console or Console(), opener)
    except aicode_tokens.SlugError as exc:
        _fail(str(exc))
        return 2
    except (StoreRefused, codex_router.RoutingError) as exc:
        _fail(str(exc))
        return 1
