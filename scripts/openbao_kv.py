import json
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import cast

MOUNT = "secret"
AUTH_MOUNT = "auth"
CODEX_CREDS = "agentihooks/codex-creds"
CLAUDE_CREDS = "agentihooks/claude-creds"
CODEX_PATH_ENV = "AGENTIHOOKS_CODEX_CREDS_PATH"
URL_ENV = "OPENBAO_URL"
TOKEN_ENV = "OPENBAO_TOKEN"
CAS_RETRIES = 3
TIMEOUT_S = 20
NOT_AN_OBJECT = "response is not a JSON object"


class OpenBaoError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"OpenBao HTTP {status}: {message}" if status else f"OpenBao request failed: {message}")
        self.status = status
        self.message = message

    @property
    def conflict(self) -> bool:
        return self.status == 400 and "check-and-set" in self.message

    @property
    def version_gone(self) -> bool:
        """The version list names a version the store holds no data of, as after a power cut."""
        return self.status == 500 and "could not find version data" in self.message


@dataclass(frozen=True)
class OpenBao:
    url: str
    token: str = field(repr=False)
    opener: Callable | None = None


def from_env(environ: Mapping[str, str], opener: Callable[..., object] | None = None) -> OpenBao | None:
    url, token = environ.get(URL_ENV), environ.get(TOKEN_ENV)
    return OpenBao(url, token, opener) if url and token else None


def codex_creds(environ: Mapping[str, str]) -> str:
    return environ.get(CODEX_PATH_ENV) or CODEX_CREDS


def header_token(token: str) -> str:
    """The token when an HTTP header can carry it; the HTTP client would repeat a refused one in its error."""
    if token.isascii() and token.isprintable():
        return token
    raise OpenBaoError(0, f"{TOKEN_ENV} holds a character an HTTP header cannot carry")


def _message(exc: urllib.error.HTTPError) -> str:
    try:
        errors = json.loads(exc.read()).get("errors") or []
    except (ValueError, AttributeError):
        errors = []
    return "; ".join(str(error) for error in errors) or str(exc.reason)


def _call(
    bao: OpenBao,
    path: str,
    body: dict | None = None,
    area: str = "data",
    method: str | None = None,
    mount: str = MOUNT,
    timeout_s: float = TIMEOUT_S,
) -> dict:
    data = None if body is None else json.dumps(body).encode()
    opener = bao.opener or urllib.request.urlopen
    try:
        headers = {"X-Vault-Token": header_token(bao.token), "Content-Type": "application/json"}
        url = f"{bao.url.rstrip('/')}/v1/{mount}/{area}/{path}"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        with opener(request, timeout=timeout_s) as response:
            raw = response.read()
        found = json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raise OpenBaoError(exc.code, _message(exc)) from None
    except urllib.error.URLError as exc:
        raise OpenBaoError(0, str(exc.reason)) from None
    except (OSError, ValueError) as exc:
        raise OpenBaoError(0, str(exc)) from None
    if not isinstance(found, dict):
        raise OpenBaoError(0, NOT_AN_OBJECT)
    return found


def read(bao: OpenBao, path: str) -> tuple[dict[str, str], int]:
    try:
        found = _call(bao, path).get("data") or {}
    except OpenBaoError as exc:
        if exc.status == 404:
            return {}, 0
        raise
    return dict(found.get("data") or {}), int((found.get("metadata") or {}).get("version") or 0)


def merge(bao: OpenBao, path: str, entries: Mapping[str, str], stale: Iterable[str] = ()) -> int:
    stale = frozenset(stale)
    for _ in range(CAS_RETRIES + 1):
        current, version = read(bao, path)
        merged = {key: value for key, value in current.items() if key not in stale} | dict(entries)
        try:
            _call(bao, path, {"options": {"cas": version}, "data": merged})
        except OpenBaoError as exc:
            if not exc.conflict:
                raise
            conflict = exc
            continue
        return len(merged)
    raise conflict


def update(bao: OpenBao, path: str, change: Callable[[dict], Mapping]) -> int:
    for _ in range(CAS_RETRIES + 1):
        current, version = read(bao, path)
        entries = dict(change(current))
        if not entries:
            return len(current)
        try:
            _call(bao, path, {"options": {"cas": version}, "data": current | entries})
        except OpenBaoError as exc:
            if not exc.conflict:
                raise
            conflict = exc
            continue
        return len(current | entries)
    raise conflict


def create(bao: OpenBao, path: str, entries: Mapping[str, str]) -> bool:
    try:
        _call(bao, path, {"options": {"cas": 0}, "data": dict(entries)})
    except OpenBaoError as exc:
        if exc.conflict:
            return False
        raise
    return True


def surviving(bao: OpenBao, path: str) -> tuple[dict[str, str], int]:
    """The data of the newest version before the current one that the store still holds, empty without one, and the
    number of the current version. Only for a record whose older version may stand in for a newer one: never a login."""
    reply = cast(dict[str, dict[str, object]], _call(bao, path, area="metadata"))
    found = reply.get("data") or {}
    current = int(cast(int, found.get("current_version") or 0))
    for number in sorted(map(int, cast(dict[str, object], found.get("versions") or {})), reverse=True):
        if number >= current:
            continue
        try:
            data, version = read(bao, f"{path}?version={number}")
        except OpenBaoError as exc:
            if not exc.version_gone:
                raise
            continue
        if version:
            return data, current
    return {}, current


def revive(bao: OpenBao, path: str) -> None:
    """Write the surviving version of a record as its newest one, unless another writer was first."""
    data, current = surviving(bao, path)
    try:
        _call(bao, path, {"options": {"cas": current}, "data": data})
    except OpenBaoError as exc:
        if not exc.conflict:
            raise


def delete(bao: OpenBao, path: str) -> None:
    try:
        _call(bao, path, area="metadata", method="DELETE")
    except OpenBaoError as exc:
        if exc.status != 404:
            raise


def create_token(bao: OpenBao, role: str, body: Mapping[str, object]) -> tuple[str, str]:
    """Create a token through the token role and return its client token and accessor."""
    reply: dict[str, object] = _call(bao, f"create/{role}", dict(body), area="token", mount=AUTH_MOUNT)
    granted = reply.get("auth")
    found: dict[str, object] = granted if isinstance(granted, dict) else {}
    token, accessor = found.get("client_token"), found.get("accessor")
    if not token or not accessor:
        raise OpenBaoError(0, f"the {role} token create reply holds no client token and accessor")
    return str(token), str(accessor)


def revoke_accessor(bao: OpenBao, accessor: str) -> None:
    """Revoke the token behind accessor, with every token it created."""
    _call(bao, "revoke-accessor", {"accessor": accessor}, area="token", mount=AUTH_MOUNT)


def lookup_accessor(bao: OpenBao, accessor: str) -> str:
    try:
        reply = cast(
            dict[str, object],
            _call(bao, "lookup-accessor", {"accessor": accessor}, area="token", mount=AUTH_MOUNT, timeout_s=1.0),
        )
        found = reply.get("data")
        if not isinstance(found, dict):
            return "unknown"
        data = cast(dict[str, object], found)
        return "valid" if data.get("accessor") == accessor else "unknown"
    except OpenBaoError as exc:
        return "invalid" if exc.status == 400 and exc.message == "invalid accessor" else "unknown"
    except Exception:
        return "unknown"


def renew_self(bao: OpenBao) -> None:
    """Extend the life of the client's own token."""
    _call(bao, "renew-self", {}, area="token", mount=AUTH_MOUNT)


def revoke_self(bao: OpenBao) -> None:
    """End the client's own token, with every token it created."""
    _call(bao, "revoke-self", {}, area="token", mount=AUTH_MOUNT)


def summary(path: str, names: Iterable[str], total: int) -> str:
    return f"OpenBao {MOUNT}/{path}: wrote {', '.join(sorted(names))} ({total} keys total)"
