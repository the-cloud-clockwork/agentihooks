"""Native Claude is the only refresher of the master login; this module never asks for an OAuth grant."""

import fcntl
import hashlib
import json
import os
import secrets
import shutil
import socket
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from hooks import config as hooks_config
from hooks.context import account_sessions, profile_chain
from hooks.context.account_sessions import API_MARKER, INTERACTIVE_PREFIX, TOKEN_PREFIX
from hooks.proc import start_time
from scripts import aicode_tokens, master_login_history, master_login_provenance, openbao_kv
from scripts.claude_config import claude_home, claude_json, outside_login
from scripts.profiles import binding, homes
from scripts.routing import launch_override, master_account, native_login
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
RENDERS = "renders.json"
OWNER = "owner.json"
LINKED = "linked"
STARTS = "starts"
FAILED = "failed.json"
MARK = "renewal-refused.json"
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
BROWSER_ENDED = "{reason}; the browser login ended in {outcome}"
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
ASKED, REFUSED = "asked", "refused"
RECORD_KEYS = ("grant", "account", "epoch", "generation", "renewer", ASKED, REFUSED)
RENEWAL = "refreshToken"
ENDS = "refreshTokenExpiresAt"
PUBLISH, TAKE, CURRENT, UNPUBLISHED = "publish", "take", "current", "not published"
OTHER = "another account, left alone"
UNREAD = "record not read"
FAULT = "pass failed"
TEND_FAILED = "master login slot {number} was not tended: {error}"
OTHER_ACCOUNT = "the master login here is of {here} and the stored one of {kept}: neither replaces the other"
FORMER = "former-login-{at}.json"
UNPLACED = "unplaced-login-{at}.json"
UNPLACED_KEPT = "a master login with its renewal key has no place in the record and is kept in {path}"
MOVED = "account-moved.json"
SEATS = ("master", "slave")
RENEW_AHEAD_S = 285
TAKEOVER_AHEAD_S = 120
SEND_WITHIN_S = 10
REQUEST_S = SEND_WITHIN_S + native_login.PROBE_TIMEOUT_S + native_login.REFRESH_S + 5
RENEWING = "renewal"
REFRESH_LOCK = native_login.REFRESH_LOCK
RENEWAL_WAIT_S = 30.0
POD_ENVS = ("KUBERNETES_SERVICE_HOST", "AGENTIHOOKS_HIVE_CLUSTER_POD")
Change = Callable[[dict[str, str]], dict[str, str]]


class LoginRefused(RuntimeError):
    pass


def enabled(lane: str, harness: str) -> bool:
    return lane == LANE and harness == "claude"


def route(login: bool) -> list[str]:
    return ["--route", ROUTE] if login else []


def signed_in() -> str:
    email = (_read(home() / CONFIG).get(ACCOUNT) or {}).get("emailAddress")
    return aicode_tokens.slug(email) if email and _private(home()) else ""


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
    return _running(_read(folder / OWNER))


def prune(folder: Path) -> list[str] | None:
    """Rewrite the slot's owner record without holders whose process is gone and without an alone mark whose holder
    is gone; the names dropped, or None when the record needed no write."""
    with _locked(folder):
        held = cast(dict[str, object], _read(folder / OWNER))
        stored = cast(dict[str, int], held.get("holders") or {})
        live = _running(held)
        stale = "alone" in held and held["alone"] not in live
        if len(live) == len(stored) and not stale:
            return None
        held["holders"] = live
        _keep_starts(held, live)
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
    """The logins no other master or slave holds; a swarm agent of another lane on a slot keeps no master off it."""
    from scripts.swarm.naming import MASTER_KINDS, lane_of

    def held(number: int) -> set[str]:
        return {owner for owner in holders(root(number)) if lane_of(owner) in ("", *MASTER_KINDS)}

    return [found for number, found in logins().items() if found and held(number) <= {name}]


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
        (keeper_folder(number) / CREDENTIALS).unlink(missing_ok=True)
        for aside in (*folder.glob(FORMER.format(at="*")), *unplaced(number)):
            aside.unlink()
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
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    os.close(handle)
    staged = Path(name)
    try:
        staged.write_text(json.dumps(doc))
        staged.chmod(PRIVATE_FILE)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def _private(target: Path) -> Path | None:
    path = target / CREDENTIALS
    return path if path.is_file() and not path.is_symlink() else None


def build(rendered: Path) -> Path:
    with _locked(root()) as folder:
        return _rebuild(folder, rendered / CONFIG)


def _rebuild(folder: Path, config: Path) -> Path:
    target = folder / "claude"
    target.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
    _aside(folder, target)
    account = _read(target / CONFIG).get(ACCOUNT)
    shared = {key: value for key, value in _read(config).items() if key != ACCOUNT}
    _write(target / CONFIG, {**shared, **({ACCOUNT: account} if account else {})})
    return target


def _aside(folder: Path, target: Path) -> None:
    own = (CREDENTIALS, CONFIG)
    extra = [entry for entry in target.iterdir() if entry.is_symlink() or not entry.name.startswith(own)]
    if extra:
        aside = folder / f"copy-{time.time_ns()}"
        aside.mkdir(mode=PRIVATE_DIR)
        for entry in extra:
            entry.rename(aside / entry.name)
    (folder / RENDERS).unlink(missing_ok=True)


def slot_profile(target: Path) -> str | None:
    profile = cast("dict[str, object]", _read(target / binding.FILE)).get("profile")
    return profile if isinstance(profile, str) else None


def rendered_home(target: Path) -> Path | None:
    """The current render of the profile ``target`` was built from, None when it names no profile or that is gone."""
    from scripts.profiles import render

    profile = slot_profile(target)
    rendered = render.profile_dir(*render.split_key(profile)) if profile else None
    return rendered / "claude" if rendered else None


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
    if f"{TOKEN_PREFIX}{found}" in environ:
        _master(found, environ, (store_of or routing_store)(environ), number)
    return found


def child(environ: Mapping[str, str], target: Path, marked: str = "") -> dict[str, str]:
    kept = {name: value for name, value in environ.items() if not name.startswith(DROPPED)}
    marker = {f"{INTERACTIVE_PREFIX}{marked}": "1"} if marked else {}
    return {**kept, **marker, **dict.fromkeys(SELECTORS, str(target))}


def _alive(pid: object) -> bool:
    return isinstance(pid, int) and Path(f"/proc/{pid}").exists()


def _running(held: Mapping[str, Any], alive: Callable[[object], bool] = _alive) -> dict[str, int]:
    """The holders of an owner record whose process still runs: the pid is alive and began when the record says. A
    holder without a stored start time was written by an older version and counts by its pid."""
    starts = held.get(STARTS) or {}
    return {
        owner: pid
        for owner, pid in (held.get("holders") or {}).items()
        if alive(pid) and (owner not in starts or start_time(pid) == starts[owner])
    }


def _keep_starts(held: dict[str, Any], names: Collection[str]) -> None:
    """Leave in an owner record only the known start times of ``names``, and no such part when none is known."""
    started = (held.pop(STARTS, None) or {}).items()
    known = {owner: began for owner, began in started if owner in names and began is not None}
    if known:
        held[STARTS] = known


def claim(name: str, pid: int, alive: Callable[[object], bool] = _alive, floor: int = 0, alone: bool = False) -> int:
    with _locked(root()) as folder:
        return _claim(folder, name, pid, alive, floor, alone)[0]


@contextmanager
def holding(name: str, pid: int, *, alone: bool, number: int | None = None) -> Iterator[int]:
    """Hold the claim of slot ``number``, the current one by default, for ``name`` while the block runs and drop that
    holder when it ends."""
    with _locked(root(number)) as folder:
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
    _keep_starts(held, held["holders"])
    _write(folder / OWNER, held)


def _claim(
    folder: Path,
    name: str,
    pid: int,
    alive: Callable[[object], bool],
    floor: int,
    alone: bool = False,
    linked: bool = False,
) -> tuple[int, bool]:
    """Record ``name`` as a holder of the slot. ``linked`` says its session runs in a folder of its own and reads
    only the login from the slot's folder; any other holder may be running inside that folder."""
    held = _read(folder / OWNER)
    holders = _running(held, alive)
    others = sorted(owner for owner, found in holders.items() if found != pid)
    exclusive = held.get("alone", "")
    if not alone and exclusive.startswith("master@"):
        exclusive = ""
    blocker = next((owner for owner in (name, exclusive, *(others if alone else ())) if owner in others), None)
    if blocker:
        raise LoginRefused(HELD.format(owner=blocker))
    epoch = max(int(held.get("epoch", 0)), floor) + 1
    apart = {owner for owner in _linked(held) if owner in holders and owner != name} | ({name} if linked else set())
    marks = {**({LINKED: sorted(apart)} if apart else {}), **({"alone": name} if alone else {})}
    started = {**(held.get(STARTS) or {}), name: start_time(pid)}
    record = {"holders": {**holders, name: pid}, "epoch": epoch, STARTS: started, **marks}
    _keep_starts(record, {*holders, name})
    _write(folder / OWNER, record)
    return epoch, bool(others)


def machine() -> str:
    return socket.gethostname()


def renews() -> bool:
    """Whether this machine may hold the renewal of a master login: the workstation and a member machine may, a hive
    in a cluster pod never, though a login file lies there. The kubelet names the pod to its hive service, and the
    start script of the pod hands that on to its sessions, which the kubelet's own variable does not reach."""
    return not any(os.environ.get(name) for name in POD_ENVS)


def _date(grant: Mapping[str, object], name: str) -> int:
    found = grant.get(name)
    return int(found) if isinstance(found, (int, float, str)) and found else 0


def order(grant: Mapping[str, object]) -> tuple[int, int]:
    """Where a login of unknown origin stands among the logins of one slot: by the end date of its sign in, then by
    the end of its access, which each renewal moves. A renewal may bring the end of the sign in forward, so the
    outcome of a renewal is never judged by it. A holder counter never orders two logins."""
    return _date(grant, ENDS), _date(grant, "expiresAt")


def digest(grant: Mapping[str, object]) -> str:
    """A short digest of the access key of a login, empty with no login."""
    key = grant.get("accessToken")
    return hashlib.sha256(key.encode()).hexdigest()[:12] if isinstance(key, str) and key else ""


def mark(grant: Mapping[str, object]) -> str:
    """A login named without its keys: the digest of its access key and the time that access ends."""
    found = digest(grant)
    if not found:
        return "no login"
    ends = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(order(grant)[1] / 1000))
    return f"{found} access ends {ends}"


def _grant(target: Path) -> dict[str, object]:
    return cast("dict[str, object]", _read(target / CREDENTIALS).get(GRANT) or {})


def stored_grant(stored: Mapping[str, str]) -> dict[str, object]:
    return cast("dict[str, object]", json.loads(stored.get("grant") or "{}"))


def slot_grant(number: int) -> dict[str, object]:
    """The login slot ``number`` holds on this machine, empty with no login file."""
    return _grant(home(number)) if _private(home(number)) else {}


def _wanted(stored: Mapping[str, str]) -> dict[str, object]:
    """The login a slot folder holds of a stored record: never its renewal key, on any machine. The key lies in the
    record and, from a renewal until the record holds its outcome, in the keeper's own folder, so no session and no
    write to a slot sends it."""
    return {key: value for key, value in stored_grant(stored).items() if key != RENEWAL}


def _email(doc: object) -> str:
    found = cast("dict[str, object]", doc).get("emailAddress") if isinstance(doc, dict) else None
    return found if isinstance(found, str) else ""


def note(
    folder: Path,
    target: Path,
    event: master_login_history.Event,
    why: str = "",
    grant: Mapping[str, object] | None = None,
) -> None:
    """Add ``event`` to the history of the slot in ``folder``, with the account of ``target`` and the end dates of
    ``grant``, by default those of the login ``target`` holds. An account or a date that cannot be read is said and
    stops no launch."""
    try:
        email = _email(cast("dict[str, object]", _read(target / CONFIG)).get(ACCOUNT))
        sign_in_ends, access_ends = order(_grant(target) if grant is None else grant)
        account = aicode_tokens.slug(email) if email else ""
    except ValueError as exc:
        print(master_login_history.NOT_KEPT.format(error=exc), file=sys.stderr)
        return
    row = master_login_history.Row(
        at=time.time(),
        machine=machine(),
        event=event,
        why=why,
        account=account,
        sign_in_ends=sign_in_ends,
        access_ends=access_ends,
    )
    master_login_history.add(folder, row)


def share_history(bao: openbao_kv.OpenBao) -> None:
    """Carry the new history rows of every slot of this machine into the record all machines read."""
    for number in numbers():
        master_login_history.share(bao, root(number), number)


def other_account(stored: Mapping[str, str], target: Path) -> str:
    """Why the stored login and the login held in ``target`` never replace each other: they are of two accounts."""
    kept, here = _email(json.loads(stored.get("account") or "{}")), _email(_read(target / CONFIG).get(ACCOUNT))
    local = _grant(target)
    if not (kept and here and kept != here and (local.get("accessToken") or local.get(RENEWAL))):
        return ""
    return OTHER_ACCOUNT.format(here=aicode_tokens.slug(here), kept=aicode_tokens.slug(kept))


def after(one: Mapping[str, object], other: Mapping[str, object]) -> bool:
    """Whether login ``one`` is newer than ``other``: by the end of its sign in where both carry that date, else by
    the end of its access alone, so a login saved without the date is never taken for an old one."""
    first, second = order(one), order(other)
    return first > second if first[0] and second[0] else first[1] > second[1]


def _keeps(local: Mapping[str, object], full: Mapping[str, object]) -> bool:
    """Whether the local login stays against the stored one: it holds a key, is another login and is no older. A copy
    without the renewal key came from the record at some time, so the end of its access alone says which is older."""
    held = bool(local.get("accessToken") or local.get(RENEWAL))
    older = after(full, local) if local.get(RENEWAL) else order(full)[1] > order(local)[1]
    return held and local.get("accessToken") != full.get("accessToken") and not older


def marks(bao: openbao_kv.OpenBao | None, number: int) -> tuple[str, str]:
    """The login of slot ``number`` here and in its record, each named without its keys."""
    record = stored(bao, number) if bao is not None else {}
    return mark(_grant(home(number))), mark(stored_grant(record))


def way(stored: Mapping[str, str], target: Path) -> str:
    """How slot folder ``target`` and its stored record come to hold one login: this machine publishes a newer login
    it holds with the renewal key, takes the stored one it should hold, or both are current."""
    local, full = _grant(target), stored_grant(stored)
    if other_account(stored, target):
        return OTHER
    if local.get(RENEWAL) and (
        not full
        or after(local, full)
        or (stored_dead(stored) and (not full.get(RENEWAL) or digest(local) != digest(full)))
    ):
        return PUBLISH
    if full and _wanted(stored) != local and not _keeps(local, full):
        return TAKE
    return CURRENT


def _spent(number: int, held: Mapping[str, int], now: float) -> bool:
    """Whether the live holders of slot ``number`` can only show Login expired and may change account: the hive's
    mirror names the slot as the one the masters use now, each holder is a master or a slave, no other Claude session
    reads the slot, and the login here ended, by a date it carries, with no renewal key."""
    local, mirror = slot_grant(number), kept()
    ended = not local.get(RENEWAL) and 0 < order(local)[1] <= now * 1000
    seats = bool(held) and all(name.partition("@")[0] in SEATS for name in held)
    alone = readers().get(number, 0) <= len(held)
    return ended and seats and alone and bool(mirror) and number == current(logins(), mirror)


def former(stored: Mapping[str, str], number: int) -> bool:
    """Whether slot ``number`` here holds the former login of its slot: one of another account, older by its own
    dates than the stored one, that no live session on this machine reads and no live holder claimed, or on which
    its masters and slaves can only show Login expired. Only a sign in puts another account into a record, so the
    record is then the login of the slot."""
    if not (other_account(stored, home(number)) and after(stored_grant(stored), slot_grant(number))):
        return False
    held = holders(root(number))
    return _spent(number, held, time.time()) or not (held or in_use(number))


def _set_aside(folder: Path, target: Path) -> None:
    """Keep the former login of a slot in a file of its own beside it and, where sessions still hold the slot, note
    their names there for the hive service, which writes the account of the slot into their swarm records."""
    kept = {"grant": _grant(target), "account": _read(target / CONFIG).get(ACCOUNT)}
    _write(folder / FORMER.format(at=time.time_ns()), kept)
    names = sorted({*holders(folder), *cast("list[str]", _read(folder / MOVED).get("sessions") or [])})
    if names:
        _write(folder / MOVED, {"sessions": names})


def moved() -> dict[int, list[str]]:
    """The sessions of each slot whose login was replaced under them by one of another account, as noted beside the
    slot until the hive service settled them."""
    found = {number: cast("list[str]", _read(root(number) / MOVED).get("sessions") or []) for number in numbers()}
    return {number: names for number, names in found.items() if names}


def unnote(number: int) -> None:
    """Drop the note of slot ``number`` once none of its noted sessions holds the slot any more."""
    with _locked(root(number)) as folder:
        names = cast("list[str]", _read(folder / MOVED).get("sessions") or [])
        if not set(names) & set(holders(folder)):
            (folder / MOVED).unlink(missing_ok=True)


def _unread(number: int) -> bool:
    """Whether the last read of the record of slot ``number`` failed, which answers like an empty record."""
    return master_login_provenance.read(root(number))["recovery_store_result"] == "failed"


def _refused_here(bao: openbao_kv.OpenBao, number: int, record: dict[str, str]) -> dict[str, str]:
    """The record to restore from. Claude Code empties the login file when the service refused the renewal key, so the
    stored login this machine renews and held last is marked as refused, and no session sends its key again."""
    full, local = stored_grant(record), _grant(home(number))
    emptied = bool(local) and not (local.get("accessToken") or local.get(RENEWAL))
    held = order(full)[1] == master_login_provenance.read(root(number))["access_expires_at"]
    renewer = bool(full.get(RENEWAL)) and renews() and record.get("renewer") == machine()
    if not (emptied and held and renewer) or marked(record):
        return record
    note(root(number), home(number), "refused", master_login_history.KEY, full)
    return renewal(bao, number, time.time(), _marks(full))


def sync(environ: Mapping[str, str], number: int, read: bool = False) -> str:
    """Bring slot ``number`` of this machine and its record in OpenBao to one login, also under live holders, and
    name the way taken; ``read`` only names it. A slot with no login file here, or no store, stays as it is, and a
    record that could not be read changes nothing. The former login of the slot is kept aside before the stored one
    replaces it, and a login whose key was refused here is marked in its record before it comes back without the key."""
    bao, target = openbao_kv.from_env(environ), home(number)
    if bao is None or _private(target) is None:
        return CURRENT
    with _locked(root(number)) as folder:
        record = stored(bao, number)
        if not record and _unread(number):
            return UNREAD
        left = former(record, number)
        found = TAKE if left else way(record, target)
        if read or found in (CURRENT, OTHER):
            return found
        if found == TAKE:
            if left:
                _set_aside(folder, target)
            restore(_refused_here(bao, number, record), target, replace=left)
            return found
        if keep(bao, target, int(_read(folder / OWNER).get("epoch", 0)), number):
            return found
        return UNPUBLISHED if way(stored(bao, number), target) == PUBLISH else CURRENT


def _silent(grant: Mapping[str, object], now: float) -> bool:
    """Whether the renewer of a stored login is silent: the access ends within two minutes, or has ended, and the
    record still holds that login, though its renewer should have renewed it from five minutes before the end."""
    return order(grant)[1] <= (now + TAKEOVER_AHEAD_S) * 1000


def marked(stored: Mapping[str, str]) -> bool:
    """Whether the service refused the renewal key of the login this record holds. The mark is the digest of that
    login, so every machine reads it and a new sign in, which is another login, clears it by itself."""
    found = stored.get(REFUSED)
    return bool(found) and found == digest(stored_grant(stored))


def stored_dead(stored: Mapping[str, str]) -> bool:
    grant = stored_grant(stored)
    return marked(stored) or not grant.get(RENEWAL) or not grant.get("accessToken")


def _resting(stored: Mapping[str, str], now: float) -> bool:
    """Whether a renewal request of this record's login may be under way: the renewal was taken within the time one
    request takes. A value that is no time, or lies further ahead than that, holds nothing back."""
    try:
        return abs(now - float((stored.get(ASKED) or "").partition(":")[0])) < REQUEST_S
    except ValueError:
        return False


def _request(now: float) -> str:
    """What one taking of a renewal writes beside the renewer: its time, then its process and a random part, so no
    other pass, of this machine or another, reads it as its own."""
    return f"{int(now)}:{os.getpid()}:{secrets.token_hex(4)}"


def _takes(now: float, request: str, seen: Mapping[str, object] | None = None) -> Change:
    """Take the renewal for this machine as ``request``, where the record leaves it: this machine is its renewer, it
    names none, or the renewer it names is silent; and only while it still holds the login ``seen``, where one is
    given. A machine that never renews, a login whose key was refused and a record whose renewal was taken within
    the time of one request change nothing. An open request of another machine holds the renewal for as long as it
    is open, since the answer to it may lie on that machine alone; an open one of this machine does not, since its
    pass settles first what the last one left."""

    def change(current: dict[str, str]) -> dict[str, str]:
        grant = stored_grant(current)
        left = current.get("renewer") in (None, "", machine()) or _silent(grant, now)
        held = bool(grant) and (seen is None or grant == seen)
        free = not _resting(current, now) and (not _open(current) or _asked_here(current))
        asks = renews() and held and left and free and not marked(current)
        return {"renewer": machine(), ASKED: request} if asks else {}

    return change


def _open(stored: Mapping[str, str]) -> bool:
    """Whether the outcome of the renewal request the record names is not known yet: a closed one keeps its time
    alone."""
    return ":" in (stored.get(ASKED) or "")


def _asked_here(stored: Mapping[str, str]) -> bool:
    """Whether the record names an open renewal request of this machine."""
    return _open(stored) and stored.get("renewer") == machine()


def _closes(login: Mapping[str, object]) -> Change:
    """Close the request this machine sent for ``login``, which ended without a new login, so no answer to it lies
    anywhere. Its time stays, so the key rests for the time of one request before any machine sends it again."""

    def change(current: dict[str, str]) -> dict[str, str]:
        own = _asked_here(current) and stored_grant(current) == login
        return {ASKED: current[ASKED].partition(":")[0]} if own else {}

    return change


def _marks(login: Mapping[str, object]) -> Change:
    """Mark ``login``, whose renewal key the service just refused, only while the record still holds it."""

    def change(current: dict[str, str]) -> dict[str, str]:
        return {REFUSED: digest(login)} if stored_grant(current) == login else {}

    return change


def renewal(bao: openbao_kv.OpenBao, number: int, now: float, change: Change | None = None) -> dict[str, str]:
    """The one write of the lease of slot ``number``, a compare and set: by default it takes the renewal for this
    machine where the record leaves it. The renewer field is the lease every machine shares, and the value beside it
    says when and by which pass it was last taken: nobody takes it or sends the key again while a request may be
    under way, also where a launch took it and sent nothing. Returns the record as it stands afterwards."""
    try:
        openbao_kv.update(bao, creds(number), change or _takes(now, _request(now)))
    except openbao_kv.OpenBaoError as exc:
        print(PUBLISH_FAILED.format(error=exc), file=sys.stderr)
    return stored(bao, number)


def readers(proc: Path = homes.PROC) -> dict[int, int]:
    """Each slot whose login a live process on this machine reads, with how many Claude sessions are among them."""
    wanted = {f"{SELECTORS[1]}={home(number)}".encode(): number for number in numbers()}
    found: dict[int, int] = {}
    for entry in proc.iterdir():
        try:
            held = wanted.keys() & set((entry / "environ").read_bytes().split(b"\0")) if entry.name.isdigit() else ()
        except OSError:
            continue
        for key in held:
            session = account_sessions._is_interactive_claude(int(entry.name), proc)  # pyright: ignore[reportPrivateUsage]
            found[wanted[key]] = found.get(wanted[key], 0) + session
    return found


def in_use(number: int, proc: Path = homes.PROC) -> bool:
    """Whether a live process on this machine reads the login of slot ``number``."""
    return number in readers(proc)


def await_renewal() -> None:
    """Wait, ``RENEWAL_WAIT_S`` at most, until Claude Code renews no login here, in a slot's folder or in the keeper's
    own: a renewal cut short loses its login."""
    ends = time.monotonic() + RENEWAL_WAIT_S
    folders = [folder for number in numbers() for folder in (home(number), keeper_folder(number))]
    # Important operator order. Do not change. Nothing of ours may stop a login renewal while it runs: a key sent twice
    # makes Claude revoke the whole login.
    while any((folder / REFRESH_LOCK).exists() for folder in folders) and time.monotonic() < ends:
        time.sleep(0.1)


def keeper_folder(number: int) -> Path:
    """The keeper's own folder beside slot ``number``: the one folder that holds its renewal key, from a renewal
    until the record holds its outcome."""
    return root(number) / RENEWING


def unplaced(number: int) -> list[Path]:
    """The logins found in the keeper's folder of slot ``number`` that it could not place, kept beside the slot."""
    return sorted(root(number).glob(UNPLACED.format(at="*")))


def _keep_unplaced(folder: Path, source: Path) -> None:
    """Keep the login ``source`` holds, whose key may still be good, beside the slot in ``folder`` and name its
    file."""
    path = folder / UNPLACED.format(at=time.time_ns())
    account = cast("dict[str, object]", _read(source / CONFIG)).get(ACCOUNT)
    _write(path, {"grant": _grant(source), "account": account})
    print(UNPLACED_KEPT.format(path=path), file=sys.stderr)


def _succeeds(record: Mapping[str, str], left: Mapping[str, object], sent: Mapping[str, object] | None) -> bool:
    """Whether the login ``left`` in the keeper's folder takes the place of the login ``record`` holds. The outcome
    of the renewal of that very login does, whatever its dates say, since the old key is spent: the record still
    holds the login ``sent``, or names a request of this machine whose outcome it did not take. A login of unknown
    origin does when it is newer by its dates."""
    full = stored_grant(record)
    own = full == sent if sent is not None else _asked_here(record)
    return bool(full and left.get(RENEWAL)) and digest(left) != digest(full) and (own or after(left, full))


def _under_way(folder: Path) -> bool:
    """Whether Claude Code may be renewing in ``folder`` right now: its lock stands there and was touched within the
    time of one request. Claude Code touches it every few seconds, and a killed one leaves it behind."""
    try:
        return time.time() - (folder / REFRESH_LOCK).stat().st_mtime < REQUEST_S
    except FileNotFoundError:
        return False


def _ended(bao: openbao_kv.OpenBao, number: int, now: float, asked: Mapping[str, object], refused: bool) -> bool:
    """Write into the record of slot ``number`` that the request for the login ``asked`` ended without a new login,
    by the mark of a refused key or by closing the request, and say whether a mark that had to go in stands there."""
    record = renewal(bao, number, now, _marks(asked) if refused else _closes(asked))
    if refused and (_unread(number) or (stored_grant(record) == asked and not marked(record))):
        return False
    if refused:
        note(root(number), keeper_folder(number), "refused", master_login_history.KEY, asked)
    return True


def _settle(bao: openbao_kv.OpenBao, number: int, now: float, sent: Mapping[str, object] | None = None) -> bool:
    """Settle what a renewal left in the keeper's folder of slot ``number`` and say whether something still waits
    there for its record. A login that succeeds the stored one is published from there. The login ``sent``, or the one
    a pass of this machine that never ended took, come back with both keys blank was refused, which is how Claude Code
    answers a refused key, and is marked in its record; come back as it was, its request ended without a login and is
    closed in the record, so the key may go out again. The login file goes once the record holds its login or that
    mark, and waits while the record cannot be read; a pass that sent nothing itself leaves it while the request of
    another pass may be under way, and sends nothing meanwhile. A login with a key that has no place in the record is
    kept beside the slot and named. Where the slot holds no login file any more and its record no login, it was
    removed: nothing is stored and the file goes."""
    folder = keeper_folder(number)
    if _private(folder) is None:
        return False
    left, record = _grant(folder), stored(bao, number)
    if not record and _unread(number):
        return True
    if not record and _private(home(number)) is None:
        (folder / CREDENTIALS).unlink(missing_ok=True)
        return False
    if _succeeds(record, left, sent):
        epoch = _date(cast("dict[str, object]", _read(root(number) / OWNER)), "epoch")
        keep(bao, folder, epoch, number, renewed=True, replaces=stored_grant(record))
        record = stored(bao, number)
        if _succeeds(record, left, sent) or (not record and _unread(number)):
            return True
    if sent is None and _resting(record, now):
        return False
    if sent is None and _under_way(folder):
        return True
    asked = stored_grant(record) if sent is None and _asked_here(record) else sent
    if asked is not None and digest(left) in ("", digest(asked)):
        if not _ended(bao, number, now, asked, refused=not left.get("accessToken")):
            return True
    elif left.get(RENEWAL) and digest(left) != digest(stored_grant(record)):
        _keep_unplaced(root(number), folder)
    (folder / CREDENTIALS).unlink(missing_ok=True)
    return False


def _renew(
    environ: Mapping[str, str], bao: openbao_kv.OpenBao, number: int, now: float, asked: Mapping[str, str]
) -> None:
    """Let Claude Code renew the login of slot ``number`` in the keeper's own folder, which no session reads: the
    whole login of record ``asked`` is written there and one small request makes Claude Code send the renewal key
    under its own lock. The new login is then published from that folder, or the refused one marked."""
    folder, sent = keeper_folder(number), stored_grant(asked)
    folder.mkdir(mode=PRIVATE_DIR, exist_ok=True)
    shutil.rmtree(folder / REFRESH_LOCK, ignore_errors=True)
    _write(folder / CONFIG, {ACCOUNT: _read(home(number) / CONFIG).get(ACCOUNT)})
    _write(folder / CREDENTIALS, {GRANT: sent})
    native_login.rejected(child(environ, keeper_folder(number)), login_account(number))
    _settle(bao, number, now, sent)


def _mirror(number: int, stored: Mapping[str, str]) -> None:
    """Keep the mark of a refused login beside the slot as its record holds it, for the clock, which reads files."""
    found = stored.get(REFUSED) or ""
    if marked(stored) and _read(root(number) / MARK).get("login") != found:
        _write(root(number) / MARK, {"login": found})


def _anew(bao: openbao_kv.OpenBao, kept: Mapping[str, object]) -> bool:
    """Whether the account of a login kept aside signed in anew: the record of some slot holds a newer login of
    that account whose key the service did not refuse."""
    grant, email = cast("dict[str, object]", kept.get("grant") or {}), _email(kept.get("account"))
    for number in numbers():
        record = openbao_kv.read(bao, creds(number))[0]
        same = bool(email) and _email(json.loads(record.get("account") or "{}")) == email
        if same and not marked(record) and after(stored_grant(record), grant):
            return True
    return False


def _expire(bao: openbao_kv.OpenBao, number: int, found: str, now: float) -> None:
    """Drop each former login kept aside beside slot ``number`` once the slot holds the login of its record, the
    sign in of the kept login ended by its own date, when its renewal key is dead, and its account signed in anew.
    One saved without that date, or whose account holds no newer login, stays until the slot is removed."""
    for aside in root(number).glob(FORMER.format(at="*")) if found == CURRENT else ():
        kept = cast("dict[str, object]", _read(aside))
        ends = order(cast("dict[str, object]", kept.get("grant") or {}))[0]
        if 0 < ends <= now * 1000 and _anew(bao, kept):
            aside.unlink(missing_ok=True)


def tend(environ: Mapping[str, str], number: int, now: float | None = None) -> str:
    """One pass of the machine's keeper over slot ``number``, in use or not: settle what a renewal left in the
    keeper's own folder and send nothing while a renewed login waits there for its record; sync the slot and keep
    the mark of its record beside it; where the stored login is about to end, take its renewal for one request of
    this pass, at the time of that write and only while the record holds the login the pass read; let Claude Code
    renew that login in the keeper's folder, whole as the record holds it, unless the write left too little of the
    request's time; then publish the new login, or leave the refused one marked in the record, and bring the slot
    to it. What the slot's own login file holds decides nothing of the renewal."""

    def clock() -> float:
        return time.time() if now is None else now

    bao, target = openbao_kv.from_env(environ), home(number)
    if bao is not None and _settle(bao, number, clock()):
        return UNPUBLISHED
    found = sync(environ, number)
    if bao is None or _private(target) is None or found in (UNPUBLISHED, OTHER, UNREAD):
        return found
    record = stored(bao, number)
    _mirror(number, record)
    _expire(bao, number, found, clock())
    full = stored_grant(record)
    ahead = RENEW_AHEAD_S if record.get("renewer") == machine() else TAKEOVER_AHEAD_S
    idle = not renews() or not full or marked(record)
    if idle or order(full)[1] > (clock() + ahead) * 1000:
        return found
    at = clock()
    request = _request(at)
    asked = renewal(bao, number, at, _takes(at, request, full))
    if asked.get(ASKED) != request or clock() - at > SEND_WITHIN_S:
        return found
    _renew(environ, bao, number, at, asked)
    return sync(environ, number)


def tend_all(environ: Mapping[str, str]) -> dict[int, str]:
    """The keeper's pass over every slot that holds a login file on this machine. A fault on one slot is named and
    leaves the pass to the other slots."""
    found = dict[int, str]()
    for number in numbers():
        if _private(home(number)) is None:
            continue
        try:
            found[number] = tend(environ, number)
        except (OSError, ValueError, openbao_kv.OpenBaoError) as exc:
            print(TEND_FAILED.format(number=number, error=exc), file=sys.stderr)
            found[number] = FAULT
    return found


def publish(
    bao: openbao_kv.OpenBao,
    target: Path,
    epoch: int,
    number: int | None = None,
    replace: bool = False,
    renewed: bool = False,
    replaces: Mapping[str, object] | None = None,
) -> bool:
    """Write a newer login, replace a dead stored login, or publish an answered hand sign in over its original grant
    or a renewed login over the one it came from, ``replaces``, in one check-and-set step, and name this machine its
    renewer, unless it never renews. A login of another account goes in only with ``replace``, which the sign in
    command passes. The outcome of a renewal, ``renewed``, goes only into a record that still holds a login: a
    record emptied meanwhile is a removed slot, read in that same step, since a plain read that failed answers like
    an empty record."""
    grant = _grant(target)
    generation = order(grant)[1]
    if not grant.get(RENEWAL):
        master_login_provenance.publication(target.parent, "missing_refresh", epoch, generation)
        return False
    entries = {
        "grant": json.dumps(grant),
        "account": json.dumps(_read(target / CONFIG).get(ACCOUNT) or {}),
        "epoch": str(epoch),
        "generation": str(generation),
        **({"renewer": machine()} if renews() else {}),
    }
    refusals: list[str] = []
    refreshed: list[bool] = []

    def change(current: dict[str, str]) -> dict[str, str]:
        other = "" if replace else other_account(current, target)
        full = stored_grant(current)
        newer = (
            (
                after(grant, full)
                or (stored_dead(current) and (not full.get(RENEWAL) or digest(grant) != digest(full)))
                or (replaces is not None and full == replaces)
            )
            if current.get("grant")
            else not renewed
        )
        known = bool(current.get("grant")) and not other_account(current, target)
        refreshed[:] = [known and (renewed or order(full)[0] == order(grant)[0])]
        refusals[:] = [] if newer and not other else [other]
        return {} if refusals else entries | {key: "" for key in (ASKED, REFUSED) if current.get(key)}

    try:
        openbao_kv.update(bao, creds(number), change)
    except openbao_kv.OpenBaoError:
        master_login_provenance.publication(target.parent, "failed", epoch, generation)
        raise
    if refusals and refusals[0]:
        print(refusals[0], file=sys.stderr)
    if any(refreshed) and not refusals:
        note(target.parent, target, "refresh")
    master_login_provenance.publication(target.parent, "superseded" if refusals else "published", epoch, generation)
    return not refusals


def restore(stored: Mapping[str, str], target: Path, force: bool = False, replace: bool = False) -> bool:
    """Write the stored login into ``target`` as this machine holds it. A local login that is another one and no
    older stays, forced or not, and so does a login of another account unless ``replace``, which the sync passes
    for the former login of the slot once it is kept aside. Any other local login that still holds a renewal key of
    its own is kept beside the slot before it is replaced."""
    if not stored.get("grant"):
        master_login_provenance.recovery(target.parent, "missing", forced=force)
        return False
    full, grant, local = stored_grant(stored), _wanted(stored), _grant(target)
    epoch, generation = int(stored.get("epoch", 0)), int(stored.get("generation", 0))
    expires = order(local)[1]
    if grant == local:
        master_login_provenance.recovery(target.parent, "identical", epoch, generation, expires, force)
        return False
    if not replace and (_keeps(local, full) or other_account(stored, target)):
        master_login_provenance.recovery(target.parent, "local_newer", epoch, generation, expires, force)
        return False
    try:
        if local.get(RENEWAL) and digest(local) != digest(full) and not replace:
            _keep_unplaced(target.parent, target)
        _write(target / CREDENTIALS, {**_read(target / CREDENTIALS), GRANT: grant})
        _write(target / CONFIG, {**_read(target / CONFIG), ACCOUNT: json.loads(stored["account"])})
    except OSError:
        master_login_provenance.recovery(target.parent, "failed", epoch, generation, forced=force)
        raise
    master_login_provenance.recovery(target.parent, "restored", epoch, generation, order(grant)[1], force)
    note(target.parent, target, "restored")
    return True


def recover(target: Path, environ: Mapping[str, str]) -> bool:
    number = next((number for number in numbers() if home(number) == target), None)
    if number is None:
        return False
    return restore(stored(openbao_kv.from_env(environ), number), target, force=True)


def _usable(target: Path, environ: Mapping[str, str], found: str) -> bool:
    from scripts.routing import claude_ai, native_login

    session = claude_ai.session(environ, target, found)
    try:
        native_login.check(session, found)
        usable = not native_login.rejected(session, found)
    except native_login.LoginError:
        usable = False
    if not usable:
        note(target.parent, target, "refused", master_login_history.CHECK)
    return usable


def _awaited(stored: Mapping[str, str], now: float) -> bool:
    """Whether a pass other than this process may have a renewal request of this record's login under way. A closed
    request has ended, and a login whose key the service refused has none, though the record keeps their time."""
    asked_here = (stored.get(ASKED) or "").split(":")[1:2] == [str(os.getpid())]
    return _resting(stored, now) and _open(stored) and not marked(stored) and not asked_here


def _tended(target: Path, environ: Mapping[str, str]) -> bool:
    """Whether slot folder ``target`` holds another login after one keeper pass over its slot, for a launch whose
    login failed its check: the pass renews a stored login nobody renewed in time, in the keeper's own folder, and
    where another pass has that request under way the slot takes its outcome, awaited ``REQUEST_S`` at most. A fault
    of the pass is named and stops no launch."""
    number = next((found for found in numbers() if home(found) == target), None)
    bao = openbao_kv.from_env(environ)
    if number is None or bao is None:
        return False
    before, ends = _grant(target), time.monotonic() + REQUEST_S
    try:
        tend(environ, number)
        while _grant(target) == before and _awaited(stored(bao, number), time.time()) and time.monotonic() < ends:
            time.sleep(1.0)
            sync(environ, number)
    except (OSError, ValueError, openbao_kv.OpenBaoError) as exc:
        print(TEND_FAILED.format(number=number, error=exc), file=sys.stderr)
    return _grant(target) != before


def healed(target: Path, environ: Mapping[str, str], found: str) -> bool:
    """Whether the login of slot folder ``target``, which just failed its check, passes it after one keeper pass
    over its slot or a recovery of the stored login."""
    tended = _tended(target, environ)
    with _locked(target.parent) as folder:
        if not tended and len(holders(folder)) < 2 and not recover(target, environ):
            return False
    return _usable(target, environ, found)


def checked(target: Path, environ: Mapping[str, str], found: str) -> bool:
    return _usable(target, environ, found) or healed(target, environ, found)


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


def keep(
    bao: openbao_kv.OpenBao | None,
    target: Path,
    epoch: int,
    number: int | None = None,
    renewed: bool = False,
    replaces: Mapping[str, object] | None = None,
) -> bool:
    if bao is None:
        master_login_provenance.publication(target.parent, "unconfigured", epoch)
        return False
    try:
        return publish(bao, target, epoch, number, renewed=renewed, replaces=replaces)
    except openbao_kv.OpenBaoError as exc:
        print(PUBLISH_FAILED.format(error=exc), file=sys.stderr)
        return False


def checkpoint(environ: Mapping[str, str]) -> bool:
    """At the stop of a session on a slot, bring that slot and its record in OpenBao to one login."""
    number = next((found for found in numbers() if environ.get(SELECTORS[1]) == str(home(found))), None)
    return number is not None and sync(environ, number) in (PUBLISH, TAKE)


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
    _write(path, dict(found))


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


def _take(
    name: str, bao: openbao_kv.OpenBao | None, skip: frozenset[int] = frozenset(), first: int = 0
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
    now, held = time.time(), list[str]()
    start = {"slot": first, "account": named[first]} if first in named else None
    for number in in_order(named, now, start):
        found = named[number]
        week_left = master_logins.left(found, now)
        if reservation.primary_reserved(found, week_left, os.environ):
            held.append(f"{found or number}{RESERVED_MARKER}{week_left:.0f}% of the week left")
            continue
        if drained(found, now):
            held.append(f"{found} drained")
            continue
        with _locked(root(number)) as folder:
            try:
                floor = int(offered[number].get("epoch", 0))
                epoch = _claim(folder, name, os.getpid(), _alive, floor, linked=True)[0]
            except LoginRefused:
                held.append(f"{named[number] or number} by {', '.join(sorted(holders(folder)))}")
                continue
        return number, epoch, offered[number]
    raise LoginRefused(ALL_HELD.format(held="; ".join(held)))


def _linked(held: Mapping[str, object]) -> list[str]:
    return cast("list[str]", held.get(LINKED) or [])


def _inside(folder: Path, name: str) -> bool:
    """Whether somebody else may be running inside the slot's folder: a live holder not marked as running in a folder
    of its own, so a session an older version started there or a login in progress, or, while the slot holds a login,
    a live process with the slot folder as its config folder, though no record names it."""
    apart = _linked(cast("dict[str, object]", _read(folder / OWNER)))
    if any(owner != name and owner not in apart for owner in holders(folder)):
        return True
    target = folder / "claude"
    return _private(target) is not None and target.resolve() in homes.live_homes(homes.PROC)


def _unmark(target: Path, name: str) -> None:
    """Take the linked mark from a holder that is about to log in inside the slot's folder."""
    with _locked(target.parent) as folder:
        held = cast("dict[str, object]", _read(folder / OWNER))
        apart = [owner for owner in _linked(held) if owner != name]
        rest = {key: value for key, value in held.items() if key != LINKED}
        _write(folder / OWNER, {**rest, **({LINKED: apart} if apart else {})})


def prepare(
    environ: Mapping[str, str], cwd: Path, skip: frozenset[int] = frozenset(), first: int = 0
) -> tuple[Path, str]:
    """Claim a stored login for the agent of ``environ``, trying slot ``first`` before the current one when it is
    given."""
    source = outside_login(environ)
    rendered = claude_home(source)
    refused = refusal(rendered, cwd)
    if refused:
        raise LoginRefused(refused)
    bao = openbao_kv.from_env(environ)
    name = environ["AGENTIHOOKS_AGENT_NAME"]
    number, epoch, copy = _take(name, bao, skip, first)
    with _locked(root(number)) as folder:
        target = home(number)
        inside, joined = _inside(folder, name), any(owner != name for owner in holders(folder))
        if not inside and joined and _private(target):
            _aside(folder, target)
        elif not inside:
            target = _rebuild(folder, claude_json(source))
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


def _refused(number: int, grant: Mapping[str, object]) -> bool:
    found = digest(grant)
    return bool(found) and _read(root(number) / MARK).get("login") == found


def dead(number: int) -> bool:
    """Whether the login of slot ``number`` can never be renewed: its renewal was refused, or Claude Code emptied its
    file."""
    grant = slot_grant(number)
    return _refused(number, grant) or not grant.get("accessToken")


def refused(number: int) -> bool:
    """Whether the login of slot ``number`` was refused on this machine, whatever its end date says: it failed its
    check, or it is dead. A check fails also for a service that gave no answer in time."""
    return failed(number) or dead(number)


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


def move(environ: Mapping[str, str], cwd: Path, refused: Path, first: int = 0) -> tuple[Path, str] | None:
    """Claim the next stored slot whose login passes its check and release the refused one; None keeps the refused
    slot. Each slot that fails is marked so later launches try it last until its login changes."""
    skip = {_number(refused)}
    mark_failed(_number(refused))
    for _ in numbers():
        try:
            target, found = prepare(environ, cwd, frozenset(skip), first)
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
            return _rebuild(folder, claude_json(source))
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

    alerted = _alert_folder(environ) / "claude"
    alerted.parent.mkdir(mode=PRIVATE_DIR, parents=True, exist_ok=True)
    refused = chain.alert(environ, alerted, outcome, str(cwd))
    if refused:
        print(f"[agenti] operator login email refused: {refused}", file=sys.stderr)


def prepare_launch(environ: Mapping[str, str], cwd: Path) -> tuple[Path, str]:
    """The slot login this master starts on. LoginRefused when no stored login is usable and the browser gave none."""
    from scripts import master_login_chain as chain
    from scripts.routing import native_login

    target: Path | None = None
    reported, reason = "", ""

    def current() -> tuple[Path, str] | None:
        nonlocal target, reason
        try:
            if target is None:
                target, found = prepare(environ, cwd)
            else:
                number = _number(target)
                found = account(target, environ, number=number)
                epoch = int(_read(target.parent / OWNER)["epoch"])
                keep(openbao_kv.from_env(environ), target, epoch, number)
        except LoginRefused as exc:
            if str(exc) == NO_LOGIN or str(exc).startswith(ALL_HELD_PREFIX):
                target, reason = target or claimed_home(environ), str(exc)
                return None
            raise
        usable = _checked_or_moved(environ, cwd, target, found)
        if usable is None:
            reason = native_login.EXPIRED
            return None
        target, found = usable
        chain.notification(target, "current", "success")
        return target, found

    def browser() -> str:
        nonlocal target, reported
        try:
            target = target or browser_home(environ)
        except LoginRefused:
            reported = "failure"
            return reported
        chain.notification(target, "current", "unavailable")
        _unmark(target, environ["AGENTIHOOKS_AGENT_NAME"])
        reported = chain.authorize(environ, target)
        if reported == "success":
            note(target.parent, target, "login")
        return reported

    prepared = chain.run(current, browser)
    if prepared is not None:
        return prepared
    if target is not None:
        release(target, environ)
    if reported in ("captcha", "failure"):
        _alert(environ, reported, cwd)
    raise LoginRefused(BROWSER_ENDED.format(reason=reason, outcome=reported))


def _alert_folder(environ: Mapping[str, str]) -> Path:
    return Path(hooks_config.AGENTIHOOKS_HOME) / "master-token" / aicode_tokens.slug(environ["AGENTIHOOKS_AGENT_NAME"])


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


def launch_claude(binary: str, args: list[str], environ: Mapping[str, str], report: str) -> None:
    from scripts.claude_quota_balancer import RoutingError
    from scripts.hive.account_slots import execute
    from scripts.install import _claude_command, _write_route_report
    from scripts.routing import claude_ai
    from scripts.routing.model_route import settled

    try:
        target, found = prepare_launch(environ, Path.cwd())
    except LoginRefused as exc:
        raise RoutingError(str(exc)) from exc
    child_env = claude_ai.session(environ, target, found)
    trust_launch_folder(environ, Path(child_env["CLAUDE_CONFIG_DIR"]))
    args, swap = settled([*SETTINGS, *args], found, child_env)
    _write_route_report(report, status="routed", account=found, placement="forced", **swap)
    print(f"[agenti] account={found} route={ROUTE}", flush=True)
    execute(
        "claude",
        found,
        child_env,
        lambda env: launch_override.execvpe("claude", _claude_command(binary, args), env),
    )
