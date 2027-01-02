"""Every grant rotates the refresh token, so exactly one machine may refresh a given account."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple, cast

from hooks import config
from hooks.context.account_sessions import CODEX_TOKEN_PREFIX
from scripts import aicode_tokens, codex_login, codex_router, openbao_kv, operator_env, term_colors

PROG = "agentihooks codex refresh"
TOKEN_URL = "https://auth.openai.com/oauth/token"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
STORE_ENV = "AGENTIHOOKS_AICODE_TOKEN_STORE"
DAYS_ENV = "AGENTIHOOKS_AICODE_TOKEN_REFRESH_DAYS"
LOCAL, OPENBAO = "local", "openbao"
DEFAULT_DAYS = 3.0
DAY_S = 86400
TIMEOUT_S = 20
TOKEN_KEYS = ("access_token", "refresh_token", "id_token")
RECOVERY_FILE = "recovery.json"
LOCK_FILE = "codex-refresh.lock"
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
NO_OAUTH_ERROR = "with no OAuth error"
NOT_AUTHORITY = f"{aicode_tokens.REFRESH_FLAG} is not true: this machine is not the refresh authority"
BAD_STORE = f"{STORE_ENV} must be {LOCAL} or {OPENBAO}, not {{store!r}}"
BAO_NEEDED = f"{STORE_ENV}={OPENBAO} needs {openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV}"
BAO_UNSET = f"OpenBao not updated: {openbao_kv.URL_ENV} or {openbao_kv.TOKEN_ENV} unset"
BUSY = "another codex refresh is already running on this machine; skipping"
OK = "{slug}: {left:.1f}d left, ok"
REFRESHED = "{slug}: {left:.1f}d left, refreshed, {renewed:.1f}d left, refresh token rotated={rotated}"
FAILED = "{slug}: refresh failed: {reason}"
NO_REFRESH = "no refresh token"
NO_ACCESS = "the grant returned no access token"
WRITE_FAILED = "{slug}: write failed: {error}"
LOST = "{slug}: new token pair not persisted; run agentihooks codex login {slug}"
KEPT = "{slug}: the new token pair is kept in {path}; the next refresh stores it in OpenBao"
USING = "{slug}: using the newer pair kept in {path}"
STALE = "{slug}: removing {path}, older than the pair in OpenBao"
UNREADABLE = "{slug}: ignoring unreadable {path}"
NO_LOCAL_ACCOUNT = "{slug}: no such Codex account under {root}"
NO_BAO_ACCOUNT = "{slug}: no such Codex account in OpenBao"
LEGACY = (
    "{name}: not refreshed, the name is not a slug; sign in again with agentihooks codex login {name} "
    "to store it as {slug}"
)
FORCED = "{name}: refreshed under its old name; agentihooks codex login {name} stores it as {slug}"
UNUSABLE = "{name}: not refreshed, the name cannot become a slug; sign in again with agentihooks codex login <slug>"
UNRENEWABLE = "{slug}: {env} cannot be renewed here, {why}; sign in with agentihooks codex login {slug}"
NO_LOGIN = "no Codex login under {root}"
NO_BAO_REFRESH = "OpenBao holds no refresh token for it"
REMOVING = "{slug}: login expired {days:.0f} days ago and cannot be renewed; removing its saved copies"
REFUSALS = frozenset({400, 401})
TAKEN = "{slug}: took the newer login from OpenBao, it ends {ends}"


class GrantError(RuntimeError):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(f"HTTP {status} {error or NO_OAUTH_ERROR}" if status else f"unreachable: {error}")
        self.status = status
        self.error = error


def _oauth_error(exc: urllib.error.HTTPError) -> str:
    try:
        error = json.loads(exc.read()).get("error")
    except (ValueError, AttributeError):
        return ""
    if isinstance(error, dict):
        error = cast("dict[str, Any]", error).get("code")
    return error if isinstance(error, str) else ""


def grant(refresh_token: str, opener: Callable[..., Any] = urllib.request.urlopen) -> dict[str, Any]:
    form = {"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": CLIENT_ID}
    data = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(TOKEN_URL, data=data, headers={"Accept": "application/json"})
    try:
        with opener(request, timeout=TIMEOUT_S) as response:
            found = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise GrantError(exc.code, _oauth_error(exc)) from None
    except urllib.error.URLError as exc:
        raise GrantError(0, str(exc.reason)) from None
    except (OSError, ValueError) as exc:
        raise GrantError(0, str(exc)) from None
    return cast("dict[str, Any]", found) if isinstance(found, dict) else {}


@dataclass(frozen=True)
class Deps:
    grant: Callable[[str], dict[str, Any]] = grant
    opener: Callable[..., Any] | None = None
    now: Callable[[], float] = field(default=time.time)


@dataclass(frozen=True)
class Run:
    force: str
    days: float
    bao: openbao_kv.OpenBao | None
    deps: Deps
    creds: str = openbao_kv.CODEX_CREDS
    tokens: tuple[str, ...] = ()
    exported: Mapping[str, str] = field(default_factory=dict[str, str])
    unrenewable: set[str] = field(default_factory=set[str])


class Outcome(NamedTuple):
    ok: bool
    saved: bool = False


GRANT_FAILED = Outcome(ok=False)


def _expiry(token: str | None) -> int | None:
    exp = cast("Callable[[str], dict[str, Any]]", codex_router._claims)(str(token)).get("exp")
    return exp if isinstance(exp, int) else None


def _days_left(token: str | None, now: float) -> float:
    exp = _expiry(token)
    return 0.0 if exp is None else (exp - now) / DAY_S


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _failed(slug: str, reason: str) -> dict[str, Any]:
    print(term_colors.red(FAILED.format(slug=slug, reason=reason)))
    return {}


def _ended(token: str | None, now: float) -> bool:
    return codex_router.long_expired(_expiry(token), now)


def _note_ended(run: Run, slug: str, access: str | None) -> None:
    if not run.force and _ended(access, run.deps.now()):
        run.unrenewable.add(slug)


def _remove(slug: str, token: str | None, environ: Mapping[str, str], deps: Deps, everywhere: bool) -> None:
    """Sign a login out that ended long ago and cannot be renewed, in OpenBao too when everywhere is set."""
    from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
    from scripts import codex_logout

    line = REMOVING.format(slug=slug, days=-_days_left(token, deps.now()))
    print(term_colors.yellow(line))
    log(line)
    _attempt(
        slug,
        lambda: codex_logout.main([slug, "--openbao" if everywhere else "--no-openbao"], environ, opener=deps.opener),
    )


def _remove_ended(run: Run, environ: Mapping[str, str]) -> None:
    """Remove the saved copies of each login this run found ended and not renewable, unless OpenBao holds a newer one."""
    if not run.unrenewable:
        return
    secret: Mapping[str, str] = {}
    if run.bao is not None:
        try:
            secret, _ = openbao_kv.read(run.bao, run.creds)
        except openbao_kv.OpenBaoError as exc:
            print(term_colors.red(f"OpenBao read failed: {exc}"))
            return
    now = run.deps.now()
    for slug in sorted(run.unrenewable):
        env_name = f"{CODEX_TOKEN_PREFIX}{slug}"
        home = codex_login._tokens(codex_login.homes() / slug)  # pyright: ignore[reportPrivateUsage]
        saved = [
            token for token in (secret.get(env_name), home.get("access_token"), run.exported.get(env_name)) if token
        ]
        if saved and all(_ended(token, now) for token in saved):
            _remove(slug, max(saved, key=lambda token: _expiry(token) or 0), environ, run.deps, run.bao is not None)


def _renew(slug: str, access: str | None, refresh: str | None, run: Run) -> dict[str, Any] | None:
    now = run.deps.now()
    left = _days_left(access, now)
    if not run.force and left >= run.days:
        print(OK.format(slug=slug, left=left))
        return None
    if not refresh:
        _note_ended(run, slug, access)
        return _failed(slug, NO_REFRESH)
    try:
        fresh = run.deps.grant(refresh)
    except GrantError as exc:
        if exc.status in REFUSALS:
            _note_ended(run, slug, access)
        return _failed(slug, str(exc))
    if not fresh.get("access_token"):
        return _failed(slug, NO_ACCESS)
    fresh = {key: fresh[key] for key in TOKEN_KEYS if fresh.get(key)}
    fresh.setdefault("refresh_token", refresh)
    rotated = _digest(refresh) != _digest(fresh["refresh_token"])
    renewed = _days_left(fresh["access_token"], now)
    print(REFRESHED.format(slug=slug, left=left, renewed=renewed, rotated=rotated))
    return fresh


def _load(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", found) if isinstance(found, dict) else {}


def _save_auth(path: Path, fresh: dict[str, Any], now: float) -> None:
    auth = _load(path)
    tokens = cast("dict[str, Any]", auth.get("tokens")) if isinstance(auth.get("tokens"), dict) else {}
    auth["tokens"] = {**tokens, **fresh}
    auth["last_refresh"] = time.strftime(STAMP_FORMAT, time.gmtime(now))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    aicode_tokens.atomic_write(path, json.dumps(auth).encode(), 0o600)


def _entries(slug: str, fresh: dict[str, Any]) -> dict[str, str]:
    return {
        f"{CODEX_TOKEN_PREFIX}{slug}": fresh["access_token"],
        f"{codex_login.REFRESH_PREFIX}{slug}": fresh["refresh_token"],
    }


def _store(run: Run, entries: dict[str, str]) -> bool:
    try:
        total = openbao_kv.merge(cast("openbao_kv.OpenBao", run.bao), run.creds, entries)
    except Exception as exc:
        print(term_colors.red(f"OpenBao write failed: {exc}"))
        return False
    print(openbao_kv.summary(run.creds, entries, total))
    return True


def _select(names: list[str], force: str) -> list[str]:
    kept: list[str] = []
    for name in names:
        try:
            found = aicode_tokens.slug(name)
        except aicode_tokens.SlugError:
            if not force:
                print(term_colors.yellow(UNUSABLE.format(name=name)))
            continue
        if force and found != force:
            continue
        if found != name:
            print(term_colors.yellow((FORCED if force else LEGACY).format(name=name, slug=found)))
        if force or found == name:
            kept.append(name)
    return kept


def _logins(root: Path) -> list[str]:
    return sorted(path.name for path in root.iterdir() if (path / "auth.json").is_file()) if root.is_dir() else []


def _local_accounts(root: Path, force: str) -> list[Path]:
    return [root / name for name in _select(_logins(root), force)]


def _unrenewable(run: Run, renewable: list[str], why: str) -> None:
    """Names each token account in this environment that the run holds nothing to renew with."""
    if run.force:
        return
    for slug in run.tokens:
        if slug not in renewable:
            env = f"{CODEX_TOKEN_PREFIX}{slug}"
            print(term_colors.yellow(UNRENEWABLE.format(slug=slug, env=env, why=why)))
            _note_ended(run, slug, run.exported.get(env))


def _attempt(slug: str, action: Callable[[], object]) -> bool:
    try:
        action()
    except OSError as exc:
        print(term_colors.red(WRITE_FAILED.format(slug=slug, error=exc)))
        return False
    return True


def _refresh_local(run: Run, home: Path) -> Outcome | None:
    slug = home.name
    tokens = cast("Callable[[Path], dict[str, Any]]", codex_login._tokens)(home)
    fresh = _renew(slug, tokens.get("access_token"), tokens.get("refresh_token"), run)
    if fresh is None:
        return None
    if not fresh:
        return GRANT_FAILED
    saved = _attempt(slug, lambda: _save_auth(home / "auth.json", fresh, run.deps.now()))
    rc_entry = {f"{CODEX_TOKEN_PREFIX}{slug}": fresh["access_token"]}
    block = _attempt(slug, lambda: aicode_tokens.write_rc(aicode_tokens.rc_file(), rc_entry))
    stored = _store(run, _entries(slug, fresh)) if run.bao else None
    if not saved and not stored:
        print(term_colors.red(LOST.format(slug=slug)))
    return Outcome(saved and block and stored is not False, saved)


def run_local(run: Run) -> int:
    root = codex_login.homes()
    homes = _local_accounts(root, run.force)
    if run.force and not homes:
        print(term_colors.red(NO_LOCAL_ACCOUNT.format(slug=run.force, root=root)))
        return 1
    _unrenewable(run, _logins(root), NO_LOGIN.format(root=root))
    outcomes = [outcome for home in homes if (outcome := _refresh_local(run, home)) is not None]
    if run.bao is None and any(outcome.saved for outcome in outcomes):
        print(term_colors.yellow(BAO_UNSET))
    return sum(not outcome.ok for outcome in outcomes)


def _bao_accounts(secret: Mapping[str, str], force: str) -> list[str]:
    prefix = codex_login.REFRESH_PREFIX
    found = [key.removeprefix(prefix) for key in sorted(secret) if key.startswith(prefix)]
    return _select(found, force)


def _recovery(slug: str) -> Path:
    return codex_login.homes() / slug / RECOVERY_FILE


def _recovered(slug: str, access: str | None) -> dict[str, Any] | None:
    path = _recovery(slug)
    if not path.exists():
        return None
    tokens = cast("Callable[[Path, str], dict[str, Any]]", codex_login._tokens)(path.parent, path.name)
    kept = _expiry(tokens.get("access_token"))
    if not tokens.get("refresh_token") or kept is None:
        print(term_colors.yellow(UNREADABLE.format(slug=slug, path=path)))
        return None
    current = _expiry(access)
    if current is not None and kept <= current:
        print(term_colors.yellow(STALE.format(slug=slug, path=path)))
        _attempt(slug, path.unlink)
        return None
    return {key: tokens[key] for key in TOKEN_KEYS if tokens.get(key)}


def _store_or_recover(run: Run, slug: str, fresh: dict[str, Any]) -> bool:
    if _store(run, _entries(slug, fresh)):
        return True
    recovery = _recovery(slug)
    if _attempt(slug, lambda: _save_auth(recovery, fresh, run.deps.now())):
        print(KEPT.format(slug=slug, path=recovery))
    else:
        print(term_colors.red(LOST.format(slug=slug)))
    return False


def _refresh_bao(run: Run, secret: Mapping[str, str], slug: str) -> bool:
    access, refresh = secret.get(f"{CODEX_TOKEN_PREFIX}{slug}"), secret[f"{codex_login.REFRESH_PREFIX}{slug}"]
    recovered = _recovered(slug, access)
    if recovered:
        print(USING.format(slug=slug, path=_recovery(slug)))
        access, refresh = recovered["access_token"], recovered["refresh_token"]
    fresh = _renew(slug, access, refresh, run)
    if fresh == {}:
        return False
    fresh = fresh or recovered
    if not fresh:
        return True
    stored = _store_or_recover(run, slug, fresh)
    if stored and recovered:
        _attempt(slug, _recovery(slug).unlink)
    rc_entry = {f"{CODEX_TOKEN_PREFIX}{slug}": fresh["access_token"]}
    block = _attempt(slug, lambda: aicode_tokens.update_existing(aicode_tokens.rc_file(), rc_entry))
    return stored and block


def run_openbao(run: Run) -> int:
    try:
        secret, _ = openbao_kv.read(cast("openbao_kv.OpenBao", run.bao), run.creds)
    except openbao_kv.OpenBaoError as exc:
        print(term_colors.red(f"OpenBao read failed: {exc}"))
        return 1
    slugs = _bao_accounts(secret, run.force)
    if run.force and not slugs:
        print(term_colors.red(NO_BAO_ACCOUNT.format(slug=run.force)))
        return 1
    prefix = codex_login.REFRESH_PREFIX
    _unrenewable(run, [key.removeprefix(prefix) for key in secret if key.startswith(prefix)], NO_BAO_REFRESH)
    return [_refresh_bao(run, secret, slug) for slug in slugs].count(False)


def _newer(mine: str, theirs: str) -> bool:
    """Whether theirs is of the same account as mine and ends later; a token that names neither date nor account is
    never the newer one."""
    from scripts import codex_slots

    own, other = _expiry(mine), _expiry(theirs)
    owners = [codex_slots._owner({"access_token": token}) for token in (mine, theirs)]  # pyright: ignore[reportPrivateUsage]
    same = codex_slots._same(*owners)  # pyright: ignore[reportPrivateUsage]
    return own is not None and other is not None and own < other and same is True


def _take(slug: str, access: str, refresh: str, exported: str, now: float) -> bool:
    """Put a pair from OpenBao over each older copy this machine keeps of that login."""
    home, env_name = codex_login.homes() / slug, f"{CODEX_TOKEN_PREFIX}{slug}"
    tokens = codex_login._tokens(home)  # pyright: ignore[reportPrivateUsage]
    fresh = {"access_token": access, "refresh_token": refresh}
    done: list[bool] = []
    if _newer(str(tokens.get("access_token") or ""), access):
        done.append(_attempt(slug, lambda: _save_auth(home / codex_login.AUTH, fresh, now)))
    if _newer(exported, access):
        rc = aicode_tokens.rc_file()
        done.append(_attempt(slug, lambda: aicode_tokens.update_existing(rc, {env_name: access})))
    if not done or not all(done):
        return False
    ends = time.strftime(codex_login.EXPIRY_FORMAT, time.gmtime(_expiry(access)))
    print(TAKEN.format(slug=slug, ends=ends))
    return True


def take_over(environ: Mapping[str, str] | None = None, deps: Deps | None = None) -> int:
    """Take each login another machine renewed from OpenBao while the older copy here is still alive, and return how
    many were taken. The older copy holds a used renewal key, and a Codex session that reads it again before it renews
    finds the newer pair and asks for nothing. The machine that renews takes none."""
    environ, deps = os.environ if environ is None else environ, deps or Deps()
    bao = openbao_kv.from_env(environ, deps.opener)
    if bao is None or aicode_tokens.refresh_authority(environ):
        return 0
    with exclusive() as held:
        if not held:
            print(term_colors.yellow(BUSY))
            return 0
        try:
            secret, _ = openbao_kv.read(bao, openbao_kv.codex_creds(environ))
        except openbao_kv.OpenBaoError as exc:
            print(term_colors.red(f"OpenBao read failed: {exc}"))
            return 0
        exported = operator_env.block_tokens()
        named = [name for name in exported if name.startswith(CODEX_TOKEN_PREFIX)]
        slugs = {*_logins(codex_login.homes()), *(name.removeprefix(CODEX_TOKEN_PREFIX) for name in named)}
        taken = 0
        for slug in sorted(slugs):
            env_name = f"{CODEX_TOKEN_PREFIX}{slug}"
            access, refresh = secret.get(env_name), secret.get(f"{codex_login.REFRESH_PREFIX}{slug}")
            if access and refresh:
                taken += _take(slug, access, refresh, exported.get(env_name, ""), deps.now())
            _remove_own_ended(slug, access, exported.get(env_name), environ, deps)
        return taken


def _remove_own_ended(
    slug: str, stored: str | None, exported: str | None, environ: Mapping[str, str], deps: Deps
) -> None:
    """Remove this machine's copies of a login that ended long ago, once no copy here or in OpenBao is newer."""
    home = codex_login._tokens(codex_login.homes() / slug)  # pyright: ignore[reportPrivateUsage]
    own = [token for token in (home.get("access_token"), exported) if token]
    if own and all(_ended(token, deps.now()) for token in (*own, *((stored,) if stored else ()))):
        _remove(slug, max(own, key=lambda token: _expiry(token) or 0), environ, deps, everywhere=False)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG)
    parser.add_argument("--force")
    parser.add_argument("--days", type=float)
    return parser


def _days(option: float | None, environ: Mapping[str, str]) -> float:
    if option is not None:
        return option
    try:
        return float(environ.get(DAYS_ENV) or DEFAULT_DAYS)
    except ValueError:
        return DEFAULT_DAYS


@contextlib.contextmanager
def exclusive(wait: bool = False) -> Generator[bool]:
    path = Path(config.AGENTIHOOKS_HOME) / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def _settings(args: list[str], environ: Mapping[str, str], deps: Deps) -> tuple[str, Run]:
    options = _parser().parse_args(args)
    force = aicode_tokens.slug(options.force) if options.force else ""
    store = (environ.get(STORE_ENV) or LOCAL).strip().lower()
    if store not in (LOCAL, OPENBAO):
        raise ValueError(BAD_STORE.format(store=store))
    bao = cast("Callable[[Mapping[str, str], Any], openbao_kv.OpenBao | None]", openbao_kv.from_env)(
        environ, deps.opener
    )
    named = {name.removeprefix(CODEX_TOKEN_PREFIX) for name in environ if name.startswith(CODEX_TOKEN_PREFIX)}
    tokens = tuple(
        sorted(slug for slug in named - {"", codex_router.API_ACCOUNT} if environ[CODEX_TOKEN_PREFIX + slug])
    )
    return store, Run(force, _days(options.days, environ), bao, deps, openbao_kv.codex_creds(environ), tokens, environ)


def main(args: list[str], environ: Mapping[str, str] | None = None, deps: Deps | None = None) -> int:
    environ = os.environ if environ is None else environ
    if not aicode_tokens.refresh_authority(environ):
        print(NOT_AUTHORITY)
        return 0
    try:
        store, run = _settings(args, environ, deps or Deps())
    except ValueError as exc:
        print(term_colors.red(f"{PROG}: {exc}"))
        return 2
    if store == OPENBAO and run.bao is None:
        print(term_colors.red(BAO_NEEDED))
        return 1
    with exclusive() as held:
        if not held:
            print(term_colors.yellow(BUSY))
            return 0
        failures = run_openbao(run) if store == OPENBAO else run_local(run)
        _remove_ended(run, environ)
    return 1 if failures else 0
