"""Native Claude is the only refresher of the master login; this module never asks for an OAuth grant."""

import fcntl
import json
import os
import shutil
import sys
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from hooks import config as hooks_config
from hooks.context import profile_chain
from hooks.context.account_sessions import API_MARKER, INTERACTIVE_PREFIX, TOKEN_PREFIX
from scripts import aicode_tokens, master_login_provenance, openbao_kv
from scripts.claude_config import claude_home, claude_json, outside_login
from scripts.profiles import binding
from scripts.routing import launch_override, master_account
from scripts.routing.settings import SettingsStore, open_store

ROUTE = "master-login"
ORDER_ENV = "AGENTIHOOKS_MASTER_LOGIN_ORDER"
LANE = "master"
SETTINGS = ["--settings", '{"forceLoginMethod":"claudeai"}']
LOGIN = ["auth", "login"]
CREDENTIALS = ".credentials.json"
CONFIG = ".claude.json"
ACCOUNT = "oauthAccount"
GRANT = "claudeAiOauth"
MANIFESTS = ("claude.sources.json", "claude.mounts.json")
RUNTIME_SETTINGS = ("modelSettings",)
RENDERS = "renders.json"
OWNER = "owner.json"
FAILED = "failed.json"
LOCK = "owner.lock"
CREDS = "agentihooks/master-claude-login"
SLOT_ENV = "AGENTIHOOKS_MASTER_LOGIN_SLOT"
SLOT_FILE = "master-login.slot"
CURRENT_FILE = "master-login.current"
MAX_SLOTS = int(os.environ.get("AGENTIHOOKS_MASTER_LOGIN_SLOTS", "5"))
SLOT_RANGE = "master login slot {number} is outside 1 to {cap}"
MANAGED = Path("/etc/claude-code/managed-settings.json")
SELECTORS = ("CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR")
REINTRODUCED = (
    "CLAUDE_CODE_OAUTH_",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_VERTEX_",
    "ANTHROPIC_FOUNDRY_",
    "AWS_BEARER_TOKEN_BEDROCK",
    "CLAUDE_CODE_USE_",
    TOKEN_PREFIX,
    *SELECTORS,
)
DROPPED = (
    *REINTRODUCED,
    API_MARKER,
    INTERACTIVE_PREFIX,
    "AGENTIHOOKS_ROUTE_ACCOUNT",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "DISABLE_GROWTHBOOK",
)
PRIVATE_DIR, PRIVATE_FILE = 0o700, 0o600
NO_LOGIN = "no master claude ai login: run agentihooks claude login --master"
OFF = "the master claude ai login is off on this hive: set AGENTIHOOKS_MASTER_CLAUDE_LOGIN=true"
NO_QUOTA = "the master claude ai login needs workers on quota tokens; none is set"
HELD = "the master login is held by {owner}, still running"
API_HELPER = "{path} sets apiKeyHelper"
SETS = "{path} sets {names}"
FORCED = "{path} sets forceLoginMethod {value}"
SEVERAL = "several legacy master claude ai logins, keep one: {paths}"
LEGACY_HELD = "the legacy master login {path} is held by {owner}, still running"
LEGACY = "master-claude"
PUBLISH_FAILED = "master login recovery copy not stored: {error}"
RECOVERY_FAILED = "master login recovery copy not read: {error}"
ALL_HELD_PREFIX = "every stored master claude ai login is held by a live master"
ALL_HELD = f"{ALL_HELD_PREFIX} ({{held}}): add one with agentihooks claude login --master"
RESERVED_MARKER = " reserved at "
FULL = "all {cap} master login slots hold a login: remove one with agentihooks claude login --remove SLOT"
EMPTY = "master login slot {number} holds no login"
RECORD_KEYS = ("grant", "account", "epoch", "generation")


class LoginRefused(RuntimeError):
    pass


def enabled(slug: str, seat: str, lane: str, harness: str) -> bool:
    from scripts.swarm_v2 import front_door

    return (
        hooks_config.MASTER_CLAUDE_LOGIN is True
        and lane == LANE
        and harness == "claude"
        and front_door.holds(slug, seat)
    )


def route(login: bool) -> list[str]:
    return ["--route", ROUTE] if login else []


def signed_in() -> str:
    if hooks_config.MASTER_CLAUDE_LOGIN is not True:
        return ""
    email = (_read(home() / CONFIG).get(ACCOUNT) or {}).get("emailAddress")
    return aicode_tokens.slug(email) if email and _private(home()) else ""


def unusable() -> str:
    if hooks_config.MASTER_CLAUDE_LOGIN is not True:
        return OFF
    return ""


def slot() -> int:
    raw = os.environ.get(SLOT_ENV)
    if not raw and _slot_file().is_file():
        raw = _slot_file().read_text().strip()
    try:
        number = int(raw or 1)
    except ValueError:
        return 1
    return number if 1 <= number <= MAX_SLOTS else 1


def _slot_file() -> Path:
    return Path(hooks_config.AGENTIHOOKS_HOME) / SLOT_FILE


def use(number: int) -> None:
    if not 1 <= number <= MAX_SLOTS:
        raise LoginRefused(SLOT_RANGE.format(number=number, cap=MAX_SLOTS))
    path = _slot_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{number}\n")


def creds(number: int | None = None) -> str:
    number = number or slot()
    return CREDS if number == 1 else f"{CREDS}-{number}"


def root(number: int | None = None) -> Path:
    base = Path(hooks_config.AGENTIHOOKS_HOME)
    number = number or slot()
    return base / ("master-login" if number == 1 else f"master-login-{number}")


def home(number: int | None = None) -> Path:
    return root(number) / "claude"


def numbers() -> range:
    return range(1, MAX_SLOTS + 1)


def login_account(number: int, copy: Mapping[str, str] | None = None) -> str:
    account = _read(home(number) / CONFIG).get(ACCOUNT) or json.loads((copy or {}).get("account") or "{}")
    email = account.get("emailAddress") if isinstance(account, dict) else None
    return aicode_tokens.slug(email) if email else ""


def holders(folder: Path) -> dict[str, int]:
    held = (_read(folder / OWNER).get("holders") or {}).items()
    return {owner: pid for owner, pid in held if _alive(pid)}


def prune(folder: Path) -> list[str] | None:
    """Rewrite the slot's owner record without holders whose process is gone and without an alone mark whose holder
    is gone; the names dropped, or None when the record needed no write."""
    with _locked(folder):
        held = cast(dict[str, object], _read(folder / OWNER))
        stored = cast(dict[str, int], held.get("holders") or {})
        live = {owner: pid for owner, pid in stored.items() if _alive(pid)}
        stale = "alone" in held and held["alone"] not in live
        if len(live) == len(stored) and not stale:
            return None
        held["holders"] = live
        if stale:
            held.pop("alone")
        _write(folder / OWNER, held)
        return sorted(set(stored) - set(live))


def prune_all() -> dict[int, list[str]]:
    """Prune every slot that has an owner record; the slots rewritten and the holder names each dropped."""
    found = {number: prune(root(number)) for number in numbers() if (root(number) / OWNER).is_file()}
    return {number: names for number, names in found.items() if names is not None}


def logins() -> dict[int, str]:
    return {number: login_account(number) for number in numbers() if _private(home(number))}


def free(name: str) -> list[str]:
    return [found for number, found in logins().items() if found and set(holders(root(number))) <= {name}]


def empty() -> int:
    number = next((number for number in numbers() if not _private(home(number))), None)
    if number is None:
        raise LoginRefused(FULL.format(cap=MAX_SLOTS))
    return number


def remove(number: int, bao: openbao_kv.OpenBao | None) -> str:
    if not 1 <= number <= MAX_SLOTS:
        raise LoginRefused(SLOT_RANGE.format(number=number, cap=MAX_SLOTS))
    folder, found = root(number), login_account(number)
    if not _private(folder / "claude"):
        raise LoginRefused(EMPTY.format(number=number))
    with _locked(folder):
        held = holders(folder)
        if held:
            raise LoginRefused(HELD.format(owner=", ".join(sorted(held))))
        if bao is not None:
            openbao_kv.merge(bao, creds(number), {}, RECORD_KEYS)
        shutil.rmtree(folder / "claude")
        master_login_provenance.clear(folder, int(_read(folder / OWNER).get("epoch", 0)))
    return found


@contextmanager
def _locked(folder: Path) -> Iterator[Path]:
    folder.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
    with (folder / LOCK).open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield folder


def _read(path: Path) -> dict:
    try:
        found = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc))
    path.chmod(PRIVATE_FILE)


def _private(target: Path) -> Path | None:
    path = target / CREDENTIALS
    return path if path.is_file() and not path.is_symlink() else None


def build(rendered: Path, report: str | None = None) -> Path:
    with _locked(root()) as folder:
        target = _rebuild(folder, rendered)
    if report:
        binding.rehome(Path(report), target)
    return target


def _rebuild(folder: Path, rendered: Path, config: Path | None = None) -> Path:
    target, staging = folder / "claude", folder / "staging"
    kept = _private(target)
    grant = kept.read_bytes() if kept else None
    account = _read(target / CONFIG).get(ACCOUNT)
    shutil.rmtree(staging, ignore_errors=True)
    shutil.copytree(
        rendered,
        staging,
        symlinks=True,
        ignore=lambda found, _: [CREDENTIALS] if Path(found) == rendered else [],
    )
    staging.chmod(PRIVATE_DIR)
    if grant is not None:
        (staging / CREDENTIALS).write_bytes(grant)
        (staging / CREDENTIALS).chmod(PRIVATE_FILE)
    kept_config = {key: value for key, value in _read(config or staging / CONFIG).items() if key != ACCOUNT}
    _write(staging / CONFIG, {**kept_config, **({ACCOUNT: account} if account else {})})
    evidence = _read(staging / binding.FILE)
    (staging / binding.FILE).write_text(json.dumps({**evidence, "home": str(target.resolve())}) + "\n")
    for name in MANIFESTS:
        if (rendered.parent / name).is_file():
            shutil.copyfile(rendered.parent / name, folder / name)
    shutil.rmtree(target, ignore_errors=True)
    staging.rename(target)
    (folder / RENDERS).unlink(missing_ok=True)
    return target


def _rendered_settings(target: Path) -> Path | None:
    from scripts.profiles import render

    profile = cast("dict[str, object]", _read(target / binding.FILE)).get("profile")
    rendered = render.profile_dir(*render.split_key(profile)) if isinstance(profile, str) else None
    return rendered / "claude" / "settings.json" if rendered else None


def refresh_settings() -> list[Path]:
    """Rewrites each existing master login home's settings from its fresh profile render, keeping the runtime keys, and
    adds the sub agents the render has and the home lacks."""
    refreshed: list[Path] = []
    for number in numbers():
        path = home(number) / "settings.json"
        if not path.is_file():
            continue
        with _locked(root(number)):
            source = _rendered_settings(home(number))
            rendered = cast("dict[str, object]", _read(source)) if source is not None else {}
            if not path.is_file() or not rendered:
                continue
            current = cast("dict[str, object]", _read(path))
            kept = {key: current[key] for key in RUNTIME_SETTINGS if key in current}
            staged = path.with_name(".settings.json.staging")
            staged.write_text(json.dumps({**kept, **rendered}, indent=2) + "\n")
            staged.replace(path)
            if source is not None:
                _add_agents(source.parent / "agents", path.parent / "agents")
            refreshed.append(path)
    return refreshed


def _add_agents(rendered: Path, held: Path) -> None:
    held.mkdir(exist_ok=True)
    for agent in rendered.glob("*.md"):
        if not (held / agent.name).is_symlink() and not (held / agent.name).exists():
            (held / agent.name).symlink_to(agent.resolve())


def rerender(target: str) -> list[Path]:
    """Re-renders the target's profile homes, then refreshes every master login home from the claude render."""
    from scripts.profiles import render

    render.rerender(target)
    refreshed = refresh_settings() if target == "claude" else []
    for path in refreshed:
        print(f"[OK] Refreshed the master login settings in {path.parent}")
    return refreshed


def _adopt() -> None:
    target = home()
    if _private(target):
        return
    legacy = sorted(path for path in (Path(hooks_config.AGENTIHOOKS_HOME) / LEGACY).glob("*/claude") if _private(path))
    if len(legacy) > 1:
        raise LoginRefused(SEVERAL.format(paths=", ".join(map(str, legacy))))
    if legacy:
        path = legacy[0]
        held = _read(path.parent / OWNER)
        if _alive(held.get("pid")):
            raise LoginRefused(LEGACY_HELD.format(path=path, owner=held.get("owner")))
        shutil.rmtree(target, ignore_errors=True)
        path.rename(target)
        shutil.rmtree(path.parent)


def refusal(target: Path, cwd: Path, managed: Path | None = None) -> str:
    for path in (
        managed or MANAGED,
        target / "settings.json",
        cwd / ".claude" / "settings.json",
        cwd / ".claude" / "settings.local.json",
    ):
        settings = _read(path)
        if "apiKeyHelper" in settings:
            return API_HELPER.format(path=path)
        names = sorted(name for name in settings.get("env") or {} if name.startswith(REINTRODUCED))
        if names:
            return SETS.format(path=path, names=", ".join(names))
        if settings.get("forceLoginMethod", "claudeai") != "claudeai":
            return FORCED.format(path=path, value=settings["forceLoginMethod"])
    return ""


def routing_store(environ: Mapping[str, str]) -> SettingsStore:
    from scripts.routing import place

    return open_store(place._client(environ), environ)


def _master(found: str, environ: Mapping[str, str], store: SettingsStore, number: int | None = None) -> None:
    number = number or slot()
    harness = "claude" if number == 1 else f"claude-{number}"
    actor, now = environ["AGENTIHOOKS_AGENT_NAME"], time.time()
    if master_account.claim(store, harness, found, environ, actor, now) != found:
        store.set(f"master-account-{harness}", found, actor, now)


def account(
    target: Path,
    environ: Mapping[str, str],
    store_of: Callable[[Mapping[str, str]], SettingsStore] | None = None,
    number: int | None = None,
) -> str:
    email = (_read(target / CONFIG).get(ACCOUNT) or {}).get("emailAddress")
    if not (email and _private(target)):
        raise LoginRefused(NO_LOGIN)
    found = aicode_tokens.slug(email)
    if not any(name.startswith(TOKEN_PREFIX) for name in environ):
        raise LoginRefused(NO_QUOTA)
    if f"{TOKEN_PREFIX}{found}" in environ:
        _master(found, environ, (store_of or routing_store)(environ), number)
    return found


def child(environ: Mapping[str, str], target: Path, marked: str = "") -> dict[str, str]:
    kept = {name: value for name, value in environ.items() if not name.startswith(DROPPED)}
    marker = {f"{INTERACTIVE_PREFIX}{marked}": "1"} if marked else {}
    return {**kept, **marker, **dict.fromkeys(SELECTORS, str(target))}


def _alive(pid: object) -> bool:
    return isinstance(pid, int) and Path(f"/proc/{pid}").exists()


def claim(name: str, pid: int, alive: Callable[[object], bool] = _alive, floor: int = 0, alone: bool = False) -> int:
    with _locked(root()) as folder:
        return _claim(folder, name, pid, alive, floor, alone)[0]


@contextmanager
def holding(name: str, pid: int, *, alone: bool) -> Iterator[int]:
    """Hold the current slot's claim for ``name`` while the block runs and drop that holder when it ends."""
    with _locked(root()) as folder:
        epoch = _claim(folder, name, pid, _alive, 0, alone)[0]
    try:
        yield epoch
    finally:
        with _locked(folder):
            _drop(folder, name, pid)


def _drop(folder: Path, name: str, pid: int) -> None:
    held = _read(folder / OWNER)
    held["holders"] = {
        owner: found for owner, found in (held.get("holders") or {}).items() if (owner, found) != (name, pid)
    }
    if held.get("alone") == name and name not in held["holders"]:
        held.pop("alone")
    _write(folder / OWNER, held)


def _claim(
    folder: Path, name: str, pid: int, alive: Callable[[object], bool], floor: int, alone: bool = False
) -> tuple[int, bool]:
    held = _read(folder / OWNER)
    holders = {owner: found for owner, found in (held.get("holders") or {}).items() if alive(found)}
    others = sorted(owner for owner, found in holders.items() if found != pid)
    exclusive = held.get("alone", "")
    if not alone and exclusive.startswith("master@"):
        exclusive = ""
    blocker = next((owner for owner in (name, exclusive, *(others if alone else ())) if owner in others), None)
    if blocker:
        raise LoginRefused(HELD.format(owner=blocker))
    epoch = max(int(held.get("epoch", 0)), floor) + 1
    _write(folder / OWNER, {"holders": {**holders, name: pid}, "epoch": epoch, **({"alone": name} if alone else {})})
    return epoch, bool(others)


def publish(bao: openbao_kv.OpenBao, target: Path, epoch: int, number: int | None = None) -> bool:
    grant = _read(target / CREDENTIALS).get(GRANT) or {}
    generation = int(grant.get("expiresAt", 0))
    if not grant.get("refreshToken"):
        master_login_provenance.publication(target.parent, "missing_refresh", epoch, generation)
        return False
    try:
        stored, _ = openbao_kv.read(bao, creds(number))
        if (int(stored.get("epoch", 0)), int(stored.get("generation", 0))) >= (epoch, generation):
            master_login_provenance.publication(target.parent, "superseded", epoch, generation)
            return False
        entries = {
            "grant": json.dumps(grant),
            "account": json.dumps(_read(target / CONFIG).get(ACCOUNT) or {}),
            "epoch": str(epoch),
            "generation": str(generation),
        }
        openbao_kv.merge(bao, creds(number), entries)
    except openbao_kv.OpenBaoError:
        master_login_provenance.publication(target.parent, "failed", epoch, generation)
        raise
    master_login_provenance.publication(target.parent, "published", epoch, generation)
    return True


def restore(stored: Mapping[str, str], target: Path, force: bool = False) -> bool:
    if not stored.get("grant"):
        master_login_provenance.recovery(target.parent, "missing", forced=force)
        return False
    grant = json.loads(stored["grant"])
    local = _read(target / CREDENTIALS).get(GRANT) or {}
    epoch, generation = int(stored.get("epoch", 0)), int(stored.get("generation", 0))
    expires = int(local.get("expiresAt", 0))
    if grant == local:
        master_login_provenance.recovery(target.parent, "identical", epoch, generation, expires, force)
        return False
    if local and not force and expires >= generation:
        master_login_provenance.recovery(target.parent, "local_newer", epoch, generation, expires, force)
        return False
    try:
        _write(target / CREDENTIALS, {GRANT: grant})
        _write(target / CONFIG, {**_read(target / CONFIG), ACCOUNT: json.loads(stored["account"])})
    except OSError:
        master_login_provenance.recovery(target.parent, "failed", epoch, generation, forced=force)
        raise
    master_login_provenance.recovery(
        target.parent, "restored", epoch, generation, int(grant.get("expiresAt", 0)), force
    )
    return True


def recover(target: Path, environ: Mapping[str, str]) -> bool:
    number = next((number for number in numbers() if home(number) == target), None)
    return number is not None and restore(stored(openbao_kv.from_env(environ), number), target, force=True)


def _usable(target: Path, environ: Mapping[str, str], found: str) -> bool:
    from scripts.routing import native_login

    try:
        native_login.check(child(environ, target), found)
    except native_login.LoginError:
        return False
    return not native_login.rejected(child(environ, target), found)


def checked(target: Path, environ: Mapping[str, str], found: str) -> bool:
    if _usable(target, environ, found):
        return True
    with _locked(target.parent) as folder:
        if len(holders(folder)) < 2 and not recover(target, environ):
            return False
    return _usable(target, environ, found)


def stored(bao: openbao_kv.OpenBao | None, number: int | None = None) -> dict[str, str]:
    if bao is None:
        master_login_provenance.recovery_store(root(number), "unconfigured")
        return {}
    try:
        record = openbao_kv.read(bao, creds(number))[0]
    except openbao_kv.OpenBaoError as exc:
        master_login_provenance.recovery_store(root(number), "failed")
        print(RECOVERY_FAILED.format(error=exc), file=sys.stderr)
        return {}
    master_login_provenance.recovery_store(root(number), "loaded")
    return record


def keep(bao: openbao_kv.OpenBao | None, target: Path, epoch: int, number: int | None = None) -> bool:
    if bao is None:
        master_login_provenance.publication(target.parent, "unconfigured", epoch)
        return False
    try:
        return publish(bao, target, epoch, number)
    except openbao_kv.OpenBaoError as exc:
        print(PUBLISH_FAILED.format(error=exc), file=sys.stderr)
        return False


def checkpoint(environ: Mapping[str, str]) -> bool:
    number = next((found for found in numbers() if environ.get("CLAUDE_CONFIG_DIR") == str(home(found))), None)
    if number is None:
        return False
    epoch = int(_read(root(number) / OWNER).get("epoch", 0))
    return keep(openbao_kv.from_env(environ), home(number), epoch, number)


def _offered(bao: openbao_kv.OpenBao | None) -> dict[int, dict[str, str]]:
    copies = {number: stored(bao, number) for number in numbers()}
    return {number: copy for number, copy in copies.items() if _private(home(number)) or copy.get("grant")}


def preferred() -> dict[str, int]:
    ranks: dict[str, int] = {}
    for name in os.environ.get(ORDER_ENV, "").split(","):
        try:
            ranks.setdefault(aicode_tokens.slug(name.strip()), len(ranks))
        except aicode_tokens.SlugError:
            continue
    return ranks


def kept() -> dict[str, object]:
    """The current slot of this hive as its daemon last mirrored it here; empty before the first one."""
    return cast("dict[str, object]", _read(Path(hooks_config.AGENTIHOOKS_HOME) / CURRENT_FILE))


def keep_current(found: Mapping[str, object]) -> None:
    if found == kept():
        return
    path = Path(hooks_config.AGENTIHOOKS_HOME) / CURRENT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{CURRENT_FILE}.{os.getpid()}")
    _write(staged, dict(found))
    staged.replace(path)


def current(named: Mapping[int, str], held: Mapping[str, object]) -> int:
    """The number here of the current slot ``held`` names, by its account first; with none held, the first login of
    the operator's order, then the active slot, then the lowest number."""
    number, account = held.get("slot"), held.get("account")
    if isinstance(number, int):
        if named.get(number) == account:
            return number
        return next((found for found in sorted(named) if named[found] == account), number)
    ranks = preferred()
    return min(named, key=lambda found: (ranks.get(named[found], len(ranks)), found != slot(), found), default=slot())


def drained(account: str, now: float) -> bool:
    """Whether the week of ``account`` is used up to the line at which a master leaves it."""
    from scripts import master_logins
    from scripts.routing import reservation

    left = master_logins.left(account, now)
    return left <= 100.0 - reservation.master_leaves() or reservation.primary_reserved(account, left, os.environ)


def in_order(named: Mapping[int, str], now: float, held: Mapping[str, object] | None = None) -> list[int]:
    """The slots in the order a master tries them: from the current one upwards and round, a drained login after
    those with room and a login that failed its check last."""
    at = current(named, held or kept())
    return sorted(named, key=lambda number: (failed(number), drained(named[number], now), number < at, number))


def settle(
    named: Mapping[int, str], shared: Mapping[str, object], listed: Collection[str], now: float
) -> dict[str, object]:
    """The current slot a hive goes on with: the ``shared`` one until its week is drained, then the next number with
    room. A login this machine does not hold moves nothing while a pod of the hive has it ``listed``."""
    held = shared or kept()
    at = current(named, held)
    if at not in named or (held and named[at] != held.get("account") and held.get("account") in listed):
        return dict(held)
    if drained(named[at], now):
        at = next((number for number in in_order(named, now, held) if not drained(named[number], now)), at)
    return dict(held) if named[at] == held.get("account") else {"slot": at, "account": named[at]}


def drained_or_held(exc: LoginRefused) -> bool:
    text = str(exc)
    return text.startswith(ALL_HELD_PREFIX) and RESERVED_MARKER not in text


def _take(
    name: str, bao: openbao_kv.OpenBao | None, skip: frozenset[int] = frozenset()
) -> tuple[int, int, dict[str, str]]:
    from scripts import master_logins
    from scripts.routing import reservation

    prune_all()
    offered = _offered(bao)
    if not offered:
        with _locked(root()) as folder:
            if not holders(folder):
                _adopt()
        offered = {slot(): {}} if _private(home()) else {}
    offered = {number: copy for number, copy in offered.items() if number not in skip}
    if not offered:
        raise LoginRefused(NO_LOGIN)
    named = {number: login_account(number, copy) for number, copy in offered.items()}
    now, held, leaves = time.time(), list[str](), reservation.master_leaves()
    for number in in_order(named, now):
        found = named[number]
        week_left = master_logins.left(found, now)
        if reservation.primary_reserved(found, week_left, os.environ):
            held.append(f"{found or number}{RESERVED_MARKER}{week_left:.0f}% of the week left")
            continue
        if week_left <= 100.0 - leaves:
            held.append(f"{found} drained")
            continue
        with _locked(root(number)) as folder:
            try:
                epoch = _claim(folder, name, os.getpid(), _alive, int(offered[number].get("epoch", 0)))[0]
            except LoginRefused:
                held.append(f"{named[number] or number} by {', '.join(sorted(holders(folder)))}")
                continue
        return number, epoch, offered[number]
    raise LoginRefused(ALL_HELD.format(held="; ".join(held)))


def prepare(environ: Mapping[str, str], cwd: Path, skip: frozenset[int] = frozenset()) -> tuple[Path, str]:
    source = outside_login(environ)
    rendered = claude_home(source)
    refused = refusal(rendered, cwd)
    if refused:
        raise LoginRefused(refused)
    bao = openbao_kv.from_env(environ)
    name = environ["AGENTIHOOKS_AGENT_NAME"]
    number, epoch, copy = _take(name, bao, skip)
    with _locked(root(number)) as folder:
        target = home(number)
        shared = any(owner != name for owner in holders(folder)) and (target / binding.FILE).is_file()
        if not shared:
            target = _rebuild(folder, rendered, config=claude_json(source))
        renders = folder / f".{RENDERS}.tmp"
        _write(
            renders,
            {
                **_read(folder / RENDERS),
                name: {
                    "chain": profile_chain.rendered_chain(rendered),
                    "overlays": profile_chain.rendered_overlays(rendered),
                },
            },
        )
        renders.replace(folder / RENDERS)
        if environ.get(binding.REPORT):
            binding.rehome(Path(environ[binding.REPORT]), target, shared=shared)
        if not shared:
            restore(copy, target)
    found = account(target, environ, number=number)
    keep(bao, target, epoch, number)
    return target, found


def _stamp(number: int) -> float:
    path = home(number) / CREDENTIALS
    return path.stat().st_mtime if path.is_file() else 0.0


def mark_failed(number: int) -> None:
    """Record that slot ``number`` failed its login check, against the time its login was last written."""
    _write(root(number) / FAILED, {"credentials": _stamp(number)})


def failed(number: int) -> bool:
    """Whether slot ``number`` failed its login check and its login has not been written since."""
    return _read(root(number) / FAILED).get("credentials") == _stamp(number)


def mark_held_failed(name: str) -> list[int]:
    """Mark failed every local slot ``name`` holds, so its relaunch tries another stored login first."""
    held = [number for number in numbers() if name in holders(root(number))]
    for number in held:
        mark_failed(number)
    return held


def refresh_expires(number: int) -> int | None:
    """When slot ``number``'s login ends in epoch milliseconds, None when native Claude stored no such date."""
    grant = cast("dict[str, dict[str, object]]", _read(home(number) / CREDENTIALS)).get(GRANT) or {}
    found = grant.get("refreshTokenExpiresAt")
    return found if isinstance(found, int) else None


def spare() -> bool:
    """Whether a local slot holds a stored login that has not failed its check since that login was last written."""
    return any(_private(home(number)) is not None and not failed(number) for number in numbers())


def _number(target: Path) -> int:
    return next(number for number in numbers() if home(number) == target)


def move(environ: Mapping[str, str], cwd: Path, refused: Path) -> tuple[Path, str] | None:
    """Claim the next stored slot whose login passes its check and release the refused one; None keeps the refused
    slot. Each slot that fails is marked so later launches try it last until its login changes."""
    skip = {_number(refused)}
    mark_failed(_number(refused))
    for _ in numbers():
        try:
            target, found = prepare(environ, cwd, frozenset(skip))
        except LoginRefused:
            return None
        if checked(target, environ, found):
            release(refused, environ)
            return target, found
        release(target, environ)
        skip.add(_number(target))
        mark_failed(_number(target))
    return None


def _checked_or_moved(environ: Mapping[str, str], cwd: Path, target: Path, found: str) -> tuple[Path, str] | None:
    if checked(target, environ, found):
        return target, found
    return move(environ, cwd, target)


def rendered_overlays(home: Path, name: str | None) -> list[str]:
    found = _read(home.parent / RENDERS).get(name)
    if isinstance(found, dict):
        return found["overlays"]
    return found if isinstance(found, list) else profile_chain.rendered_overlays(home)


def rendered_chain(home: Path, name: str | None) -> list[str]:
    found = _read(home.parent / RENDERS).get(name)
    return found["chain"] if isinstance(found, dict) else profile_chain.rendered_chain(home)


def browser_home(environ: Mapping[str, str]) -> Path:
    source = outside_login(environ)
    for number in numbers():
        with _locked(root(number)) as folder:
            if _private(home(number)) or holders(folder):
                continue
            _claim(folder, environ["AGENTIHOOKS_AGENT_NAME"], os.getpid(), _alive, 0, True)
            return _rebuild(folder, claude_home(source), config=claude_json(source))
    raise LoginRefused(FULL.format(cap=MAX_SLOTS))


def release(target: Path, environ: Mapping[str, str]) -> None:
    with _locked(target.parent) as folder:
        _drop(folder, environ["AGENTIHOOKS_AGENT_NAME"], os.getpid())


def claimed_home(environ: Mapping[str, str]) -> Path | None:
    name = environ["AGENTIHOOKS_AGENT_NAME"]
    return next(
        (home(number) for number in numbers() if holders(root(number)).get(name) == os.getpid()),
        None,
    )


def _alert(environ: Mapping[str, str], outcome: str, cwd: Path) -> None:
    from scripts import master_login_chain as chain

    alerted = _token_folder(environ) / "claude"
    alerted.parent.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
    refused = chain.alert(environ, alerted, outcome, str(cwd))
    if refused:
        print(f"[agenti] operator login email refused: {refused}", file=sys.stderr)


def prepare_launch(environ: Mapping[str, str], cwd: Path) -> tuple[Path, str] | None:
    from scripts import master_login_chain as chain

    target, reported = None, None

    def current() -> tuple[Path, str] | None:
        nonlocal target
        try:
            if target is None:
                target, found = prepare(environ, cwd)
            else:
                number = next(number for number in numbers() if home(number) == target)
                found = account(target, environ, number=number)
                if environ.get(binding.REPORT):
                    binding.rehome(Path(environ[binding.REPORT]), target)
                epoch = int(_read(target.parent / OWNER)["epoch"])
                keep(openbao_kv.from_env(environ), target, epoch, number)
        except LoginRefused as exc:
            if str(exc) == NO_LOGIN or str(exc).startswith(ALL_HELD_PREFIX):
                target = target or claimed_home(environ)
                return None
            raise
        usable = _checked_or_moved(environ, cwd, target, found)
        if usable is None:
            return None
        target, found = usable
        chain.notification(target, "current", "success")
        return target, found

    def browser():
        nonlocal target, reported
        try:
            target = target or browser_home(environ)
        except LoginRefused:
            reported = "failure"
            return reported
        chain.notification(target, "current", "unavailable")
        reported = chain.authorize(environ, target)
        return reported

    def token():
        if target is not None:
            release(target, environ)
        if reported in ("captcha", "failure"):
            _alert(environ, reported, cwd)
        return None

    return chain.run(current, browser, token)


def _token_folder(environ: Mapping[str, str]) -> Path:
    return Path(hooks_config.AGENTIHOOKS_HOME) / "master-token" / aicode_tokens.slug(environ["AGENTIHOOKS_AGENT_NAME"])


def token_home(environ: Mapping[str, str]) -> Path:
    folder, source = _token_folder(environ), outside_login(environ)
    with _locked(folder):
        target = _rebuild(folder, claude_home(source), config=claude_json(source))
        (target / CREDENTIALS).unlink(missing_ok=True)
        path = target / "settings.json"
        settings = _read(path)
        settings.pop("forceLoginMethod", None)
        path.unlink(missing_ok=True)
        _write(path, settings)
    if environ.get(binding.REPORT):
        binding.rehome(Path(environ[binding.REPORT]), target)
    return target


def _token_args(args: list[str]) -> list[str]:
    result = []
    index = 0
    flags = ("--remote-control", "--remote-control-session-name-prefix")
    while index < len(args):
        argument = args[index]
        index += 1
        if argument.split("=", 1)[0] in flags:
            if "=" not in argument and index < len(args) and not args[index].startswith("--"):
                index += 1
        else:
            result.append(argument)
    return result


def _token_lock(environ: Mapping[str, str]):
    import fcntl

    from scripts.claude_quota_balancer import _cache_path

    path = _cache_path(environ).with_name("claude-route.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.open("a+", encoding="utf-8")
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def trust_launch_folder(environ: Mapping[str, str], target: Path) -> None:
    """Record the launch folder as trusted in the Claude config home target, reporting a folder left untrusted."""
    from scripts.claude_trust import WAIT_NOTICE, ensure_trusted

    trust, why = ensure_trusted(Path.cwd(), {**environ, "CLAUDE_CONFIG_DIR": str(target)})
    if trust == "untrusted":
        print(f"[agenti] Claude does not trust {Path.cwd()} ({why}); {WAIT_NOTICE}", file=sys.stderr)


def launch_token(binary: str, args: list[str], environ: Mapping[str, str], report: str, forced: bool = False) -> None:
    from hooks.context.account_sessions import sessions_by_account
    from scripts import master_login_chain as chain
    from scripts.claude_quota_balancer import (
        API_ACCOUNT,
        RoutingError,
        forced_credential,
        launch_environment,
        select_master_credential,
    )
    from scripts.hive.account_slots import Unavailable, execute
    from scripts.install import _claude_command, _write_route_report
    from scripts.routing.model_route import settled

    with _token_lock(environ):
        try:
            decision = select_master_credential(
                environ, claude_bin=binary, sessions=sessions_by_account(), exclude=(API_ACCOUNT,)
            )
        except RoutingError as exc:
            if not forced:
                raise
            decision = forced_credential(environ, exc, (API_ACCOUNT,))
        target = token_home(environ)
        trust_launch_folder(environ, target)
        child_env = {**launch_environment(decision, environ), **dict.fromkeys(SELECTORS, str(target))}

        def invoke(env: dict[str, str]) -> None:
            chain.notification(target, "token", "routed")
            final, swap = settled(_token_args(args), decision.account, env)
            routed = {"account": decision.account, "placement": "fallback", "remote_control": "off", **swap}
            _write_route_report(report, status="routed", **routed)
            print(f"[agenti] account={decision.account} route=token-fallback remote-control=off", flush=True)
            launch_override.execvpe("claude", _claude_command(binary, final), env)

        try:
            execute("claude", decision.account, child_env, invoke, master=True)
        except Unavailable as exc:
            _write_route_report(report, status="failed", error=str(exc))
            raise RoutingError(str(exc)) from exc


def launch_claude(binary: str, args: list[str], environ: Mapping[str, str], report: str) -> None:
    from scripts.claude_quota_balancer import RoutingError
    from scripts.hive.account_slots import execute
    from scripts.install import _claude_command, _write_route_report
    from scripts.routing.model_route import settled

    try:
        prepared = prepare_launch(environ, Path.cwd())
    except LoginRefused as exc:
        raise RoutingError(str(exc)) from exc
    if prepared is None:
        return launch_token(binary, args, environ, report)
    target, found = prepared
    trust_launch_folder(environ, target)
    child_env = child(environ, target, found)
    args, swap = settled([*SETTINGS, *args], found, child_env)
    _write_route_report(report, status="routed", account=found, placement="forced", **swap)
    print(f"[agenti] account={found} route={ROUTE}", flush=True)
    execute(
        "claude",
        found,
        child_env,
        lambda env: launch_override.execvpe("claude", _claude_command(binary, args), env),
    )
