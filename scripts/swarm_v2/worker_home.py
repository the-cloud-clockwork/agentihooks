import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from hooks.context import profile_chain
from hooks.context.profile_chain import BUNDLE_PROFILES
from scripts.swarm import brain_binding
from scripts.swarm_v2 import filesystem

TARGETS = ("claude", "codex")
RECORD = "execution.json"
PENDING = ".bootstrap-pending"
CHAIN = ".render-chain"
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
VARIABLE = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
SYSTEM_ROOTS = (Path("/usr/bin"), Path("/bin"), Path("/usr/local/bin"))
PROBE_SECONDS = 30
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")
BUNDLE_TREE = "bundle"
LINKED = "linked"
REVISION = "revision.json"
COMMENT = "_comment"
HEADERS = frozenset({"headers", "http_headers", "env_http_headers"})


class BootstrapError(ValueError):
    pass


@dataclass(frozen=True)
class Request:
    root: Path
    attempt: str
    templates: Path
    profiles: dict[str, str]
    interpreter: Path
    accounts: dict[str, str]
    endpoints: dict[str, str]
    uid: int
    gid: int
    bundle: Path | None = None


def _document(request: Request) -> dict:
    document = {
        "attempt": request.attempt,
        "profiles": request.profiles,
        "interpreter": str(request.interpreter),
        "accounts": request.accounts,
        "endpoints": request.endpoints,
        "uid": request.uid,
        "gid": request.gid,
    }
    return document | ({"bundle": str(request.bundle)} if request.bundle else {})


def folder(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def bundle_profiles(bundle: Path) -> Path:
    return bundle / BUNDLE_TREE / BUNDLE_PROFILES


def _from_bundle(request: Request, name: str) -> bool:
    return request.bundle is not None and folder(bundle_profiles(request.bundle) / name)


def _linked(bundle: Path) -> list[Path]:
    root = bundle / LINKED
    return sorted(path for path in root.iterdir() if folder(path)) if folder(root) else []


def bundle_digest(bundle: Path) -> str:
    return _tree_digest(bundle)


def _check_profiles(request: Request) -> None:
    if not request.profiles:
        raise BootstrapError("no target profiles requested")
    for target, name in request.profiles.items():
        if target not in TARGETS:
            raise BootstrapError(f"unsupported target: {target}")
        if not NAME.fullmatch(name):
            raise BootstrapError(f"invalid profile name: {name}")
        if not folder(request.templates / name) and not _from_bundle(request, name):
            raise BootstrapError(f"profile template not found: {name}")
    shared = request.templates / filesystem.SHARED
    if shared.is_symlink() or not shared.is_dir():
        raise BootstrapError(f"shared template not found: {filesystem.SHARED}")


def _check_accounts(request: Request) -> None:
    for target, variable in request.accounts.items():
        if target not in request.profiles:
            raise BootstrapError(f"account reference for unrequested target: {target}")
        if not VARIABLE.fullmatch(variable):
            raise BootstrapError(f"invalid account reference for {target}")


def _check_endpoints(request: Request) -> None:
    for key, url in request.endpoints.items():
        parts = urlsplit(url)
        if (
            not VARIABLE.fullmatch(key)
            or parts.scheme not in ("http", "https")
            or not parts.hostname
            or "@" in parts.netloc
        ):
            raise BootstrapError(f"invalid service endpoint: {key}")


def _validate(request: Request) -> None:
    if not NAME.fullmatch(request.attempt):
        raise BootstrapError(f"invalid attempt id: {request.attempt}")
    if request.root.is_symlink() or not request.root.is_dir():
        raise BootstrapError(f"execution root not found: {request.root}")
    _check_profiles(request)
    _check_accounts(request)
    _check_endpoints(request)
    if (os.geteuid(), os.getegid()) != (request.uid, request.gid):
        raise BootstrapError(f"bootstrap must run as {request.uid}:{request.gid}")


def _check_volume(request: Request) -> None:
    if "codex" in request.profiles and os.statvfs(request.root).f_flag & os.ST_NOEXEC:
        raise BootstrapError("execution root is mounted noexec, so the codex hook wrapper cannot run")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def _json(document: object) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _environment() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", os.defpath), "LANG": "C.UTF-8"}


def interpreter_prefix(interpreter: Path) -> Path:
    try:
        done = subprocess.run(
            [str(interpreter), "-c", "import hooks, sys; print(sys.prefix)"],
            cwd="/",
            env=_environment(),
            capture_output=True,
            text=True,
            timeout=PROBE_SECONDS,
        )
    except OSError:
        done = None
    if done is None or done.returncode:
        raise BootstrapError(f"interpreter cannot run agentihooks: {interpreter}")
    return Path(done.stdout.strip()).resolve()


def code_roots() -> list[Path]:
    from scripts.install import install_root

    return [Path(__file__).resolve().parents[2], install_root().resolve()]


def _escapes(path: Path, roots: list[Path]) -> bool:
    return not any(path.is_relative_to(root) for root in roots)


def _check_template(source: Path, name: str) -> None:
    resolved = source.resolve()
    for path in source.rglob("*"):
        if path.is_symlink() and _escapes(path.resolve(), [resolved]):
            raise BootstrapError(f"profile escapes its template: {name}")


def _tree_digest(source: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(source.rglob("*")):
        digest.update(f"{path.relative_to(source)}\0".encode())
        if path.is_symlink():
            digest.update(os.readlink(path).encode())
        elif path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _templated(request: Request) -> list[str]:
    return [name for name in sorted(set(request.profiles.values())) if not _from_bundle(request, name)]


def _profile_digests(request: Request) -> dict[str, str]:
    digests = {name: _tree_digest(request.templates / name) for name in _templated(request)}
    return digests | ({filesystem.BUNDLE: bundle_digest(request.bundle)} if request.bundle is not None else {})


def _digest(request: Request, profiles: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps([_document(request), profiles], sort_keys=True).encode()).hexdigest()


def child_command(attempt: Path, target: str) -> list[str]:
    return [sys.executable, "-m", "scripts.swarm_v2.worker_home", "render", str(attempt), target]


def child_environment(home: Path, interpreter: Path) -> dict[str, str]:
    return {
        **_environment(),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "AGENTIHOOKS_PYTHON": str(interpreter),
        "AGENTIHOOKS_MCP_SUPERVISOR": "none",
        **({brain_binding.VARIABLE: managed} if (managed := os.environ.get(brain_binding.VARIABLE)) else {}),
    }


def render(execution: filesystem.Execution, target: str) -> None:
    pending = json.loads(_text(execution.root / PENDING))
    home = execution.path("home") / target
    done = subprocess.run(
        child_command(execution.root, target),
        cwd=home,
        env=child_environment(home, Path(pending["request"]["interpreter"])),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    _write(execution.path("runtime") / f"render-{target}.log", done.stdout)
    if done.returncode:
        raise BootstrapError(f"{target} render failed with exit {done.returncode}")


def materialize(attempt: Path, target: str) -> None:
    from scripts.instruction_register import operator_rules
    from scripts.profiles import binding, browser, sources
    from scripts.profiles.render import _bundle, _chain, _features, _is_doc, _settings, claude_environment
    from scripts.swarm_v2 import broadcast_bridge
    from scripts.targets import get_adapter
    from scripts.targets._common import _install_module

    _i = _install_module()
    request = json.loads(_text(attempt / PENDING))["request"]
    name = request["profiles"][target]
    bundle = _bundle()
    try:
        dirs = _chain(name)
    except ValueError:
        dirs = []
    names = [n for n, _ in dirs]
    if name not in names:
        raise BootstrapError(f"profile did not resolve in the execution scope: {name}")
    _write(attempt / f"{CHAIN}-{target}.json", _json(names))
    content = profile_chain.unlayered(dirs, [bundle])
    roots = ([profile_chain.layer_root(bundle)] if bundle is not None else []) + [path for _, path in content]
    adapter = get_adapter(target)
    native = _settings(target, bundle, dirs)
    endpoints = {**request["endpoints"], broadcast_bridge.GRANT_FILE: str(broadcast_bridge.grant_path(attempt))}
    if target == "claude":
        claude_environment(native, dirs)
        native["env"].update(endpoints)
    native.setdefault("_agentihooks", {}).setdefault("env", {}).update(endpoints)
    adapter.write_settings(native)
    for subdir, keep in (
        ("skills", _i._skill_dir_filter()),
        ("agents", _is_doc),
        ("commands", _is_doc),
        ("rules", _is_doc),
    ):
        layers = [(subdir, _i.PACKAGE_FEATURES_DIR / subdir)]
        layers += [(root.name, root / ".claude" / subdir) for root in roots if (root / ".claude" / subdir).is_dir()]
        adapter.install_features(subdir, layers, keep)
    adapter.install_persona(dirs, names, bundle)
    home = adapter.home()
    persona = home / binding.PERSONAS[target]
    _write(persona, binding.persona(operator_rules.lapsed(bundle).drop(_text(persona))))
    sources.write(
        home.parent / f"{target}.sources.json", sources.rows(bundle, dirs, _features("rules", _is_doc, bundle, dirs))
    )
    binding.write(home, name, target)
    adapter.register_hooks_utils(name)
    servers: dict = {}
    for root in roots:
        layer = _i._native_layer_path(root, target, _i._NATIVE_MCP_NAME) or _i._native_layer_path(
            root, "claude", _i._NATIVE_MCP_NAME
        )
        if layer:
            servers.update(_i._load_native_layer(layer).get("mcpServers") or {})
    workable = {name: server for name, server in servers.items() if not name.lower().startswith(browser.EXTENSION)}
    apply = cast(Callable[[dict[str, Any], Mapping[str, str]], dict[str, Any]], brain_binding.apply)
    adapter.register_mcp(apply(browser.configure(workable, names), os.environ))


def _strings(value: object) -> list[str]:
    if isinstance(value, dict):
        return [s for key, item in value.items() if not str(key).startswith(COMMENT) for s in _strings(item)]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return [value] if isinstance(value, str) else []


def _claude_surfaces(home: Path) -> dict[str, list[str]]:
    settings = json.loads(_text(home / ".claude" / "settings.json"))
    servers = json.loads(_text(home / ".claude.json")).get("mcpServers")
    surfaces = {f"setting {key}": _strings(value) for key, value in settings.items() if key != "permissions"}
    return surfaces | {"MCP server": _strings(_unheaded(servers))}


def _unheaded(servers: object) -> object:
    if not isinstance(servers, dict):
        return servers
    return {
        name: {key: value for key, value in server.items() if key not in HEADERS}
        if isinstance(server, dict)
        else server
        for name, server in servers.items()
    }


def _wrapper(text: str) -> tuple[list[str], list[str]]:
    controls = {
        'if [[ "${1:-}" == PreToolUse ]]; then',
        "if [[ $attempt != 3 ]]; then sleep 1; fi",
        "if [[ $ready != true ]]; then",
        "exit $?",
    }
    exports, commands = [], []
    for line in text.splitlines()[1:]:
        name, _, value = line.removeprefix("export ").partition("=")
        prefix = f'"${{{name}:='
        if line.startswith("export ") and value.startswith(prefix) and value.endswith('}"'):
            exports += shlex.split(value[len(prefix) : -2])
        elif line.strip() not in controls:
            if line.startswith("    if ") and line.endswith(" -c pass >/dev/null 2>&1; then ready=true; break; fi"):
                line = line.removesuffix(" >/dev/null 2>&1; then ready=true; break; fi")
            commands.append(line)
    return exports, commands


def _codex_surfaces(home: Path) -> dict[str, list[str]]:
    codex = home / ".codex"
    config = tomllib.loads(_text(codex / "config.toml"))
    hooks = json.loads(_text(codex / "hooks.json"))["hooks"]
    exports, commands = _wrapper(_text(codex / "agentihooks-hook.sh"))
    surfaces = {f"setting {key}": _strings(value) for key, value in config.items() if key != "mcp_servers"}
    return surfaces | {
        "MCP server": _strings(_unheaded(config.get("mcp_servers"))),
        "hook command": _strings(hooks) + commands,
        "environment value": exports,
    }


def _pieces(word: str) -> list[str]:
    pieces = []
    for part in [p for item in word.split("=") for p in re.split(r":(?!//)", item)]:
        scheme, separator, rest = part.partition("://")
        if not separator:
            pieces.append(part)
        elif not SCHEME.fullmatch(scheme):
            pieces += [scheme, "/" + rest.lstrip("/")]
        elif scheme.lower().split("+")[-1] == "file":
            pieces.append(urlsplit(part).path)
    return pieces


def _paths(text: str) -> list[str]:
    try:
        words = shlex.split(text)
    except ValueError:
        words = text.split()
    pieces = [piece for word in words for piece in _pieces(word)]
    return [piece for piece in pieces if "/" in piece or "$" in piece or piece.startswith("~")]


def _leaves(path: str, roots: list[Path]) -> bool:
    if "$" in path or path.startswith("~"):
        return True
    if path.startswith("/"):
        return _escapes(Path(os.path.normpath(path)), roots)
    return ".." in Path(path).parts


def _check_home(home: Path, target: str, roots: list[Path], owner: tuple[int, int]) -> None:
    surfaces = _claude_surfaces(home) if target == "claude" else _codex_surfaces(home)
    for surface, texts in surfaces.items():
        for path in [p for text in texts for p in _paths(text)]:
            if _leaves(path, roots):
                raise BootstrapError(f"{target} {surface} leaves the execution root: {path}")
    for path in [home, *home.rglob("*")]:
        if path.is_symlink() and _escapes(path.resolve(), roots):
            raise BootstrapError(f"{target} link leaves the execution root: {path.resolve()}")
        stat = path.lstat()
        if (stat.st_uid, stat.st_gid) != owner:
            raise BootstrapError(f"{target} home holds a file not owned by {owner[0]}:{owner[1]}")


def _seed(execution: filesystem.Execution, request: Request) -> None:
    linked = []
    for name in _templated(request):
        copy = filesystem.seed(execution, request.templates / name, name)
        linked.append({"name": name, "path": str(copy)})
    filesystem.seed(execution, request.templates / filesystem.SHARED, filesystem.SHARED)
    state: dict = {}
    if request.bundle is not None:
        tree = filesystem.seed(execution, request.bundle / BUNDLE_TREE, filesystem.BUNDLE)
        state["bundle"] = {"path": str(tree)}
        for source in _linked(request.bundle):
            linked.append({"name": source.name, "path": str(filesystem.seed(execution, source, source.name))})
    for target in request.profiles:
        home = execution.path("home") / target / ".agentihooks"
        home.mkdir(parents=True, mode=0o700)
        _write(home / "state.json", _json({**state, "linked_profiles": linked}))
        if target == "claude":
            config = execution.path("home") / target / ".claude"
            config.mkdir(mode=0o700)
            _write(config / ".claude.json", _json({"hasCompletedOnboarding": True}))


def _accepted(attempt: Path, digest: str) -> dict | None:
    if not attempt.exists():
        return None
    record = attempt / RECORD
    if record.is_file():
        accepted = json.loads(_text(record))
        if accepted["digest"] != digest:
            raise BootstrapError(f"attempt {attempt.name} was accepted from a different request")
        return {**accepted, "reused": True}
    if not (attempt / PENDING).is_file():
        raise BootstrapError(f"{attempt.name} holds files bootstrap did not write")
    filesystem.remove(attempt)
    return None


def _record(request: Request, digest: str, profiles: dict[str, str], seconds: float, layout: filesystem.Layout) -> dict:
    record = {
        "schema_version": 1,
        "package": "SV2-IMG-02",
        "attempt": request.attempt,
        "digest": digest,
        "profiles": request.profiles,
        "profile_digests": profiles,
        "accounts": request.accounts,
        "endpoints": request.endpoints,
        "interpreter": str(request.interpreter),
        "homes": {target: f"{layout.roots['home']}/{target}" for target in request.profiles},
        "worker_profile_materialization_seconds": round(seconds, 3),
        "layout": filesystem.mapping(layout),
    }
    if request.bundle is not None:
        revision = request.bundle / REVISION
        record["bundle"] = {
            "revision": json.loads(_text(revision)) if revision.is_file() else None,
            "digest": bundle_digest(request.bundle),
        }
    return record


def _materialize_attempt(request: Request, profiles: dict[str, str], roots: list[Path]) -> dict:
    digest = _digest(request, profiles)
    attempt = request.root / request.attempt
    accepted = _accepted(attempt, digest)
    if accepted is not None:
        return accepted
    started = time.monotonic()
    attempt.mkdir(mode=0o700)
    try:
        layout = filesystem.load()
        _write(attempt / PENDING, _json({"request": _document(request)}))
        execution = filesystem.allocate(request.root, request.attempt, layout)
        _seed(execution, request)
        for target in request.profiles:
            render(execution, target)
            _check_home(execution.path("home") / target, target, roots, (request.uid, request.gid))
    except (BootstrapError, filesystem.LayoutError) as error:
        filesystem.remove(attempt)
        raise BootstrapError(str(error)) from error
    record = _record(request, digest, profiles, time.monotonic() - started, layout)
    record["chains"] = {target: _chain_of(attempt, target) for target in request.profiles}
    staged = attempt / f"{RECORD}.tmp"
    _write(staged, _json(record))
    staged.replace(attempt / RECORD)
    (attempt / PENDING).unlink()
    return {**record, "reused": False}


def _chain_of(attempt: Path, target: str) -> list[str]:
    path = attempt / f"{CHAIN}-{target}.json"
    chain = json.loads(_text(path))
    path.unlink()
    return chain


def bootstrap(request: Request) -> dict:
    _validate(request)
    _check_volume(request)
    for name in _templated(request):
        _check_template(request.templates / name, name)
    if request.bundle is not None:
        _check_template(request.bundle, filesystem.BUNDLE)
    roots = [request.root.resolve(), interpreter_prefix(request.interpreter), *code_roots(), *SYSTEM_ROOTS]
    profiles = _profile_digests(request)
    lock = os.open(request.root, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _materialize_attempt(request, profiles, roots)
    finally:
        os.close(lock)


def _pairs(values: list[str], flag: str) -> dict[str, str]:
    pairs = {}
    for value in values:
        key, separator, item = value.partition("=")
        if not separator:
            raise BootstrapError(f"{flag} needs KEY=VALUE: {value}")
        pairs[key] = item
    return pairs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m scripts.swarm_v2.worker_home")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("bootstrap")
    start.add_argument("--root", type=Path, default=Path("/home/worker/attempts"))
    start.add_argument("--attempt", required=True)
    start.add_argument("--templates", type=Path, default=Path("/opt/agentihooks/templates"))
    start.add_argument("--interpreter", type=Path, default=Path("/opt/venv/bin/python"))
    start.add_argument("--uid", type=int, default=10001)
    start.add_argument("--gid", type=int, default=10001)
    start.add_argument("--profile", action="append", default=[])
    start.add_argument("--account", action="append", default=[])
    start.add_argument("--endpoint", action="append", default=[])
    start.add_argument("--bundle", type=Path)
    child = commands.add_parser("render")
    child.add_argument("attempt", type=Path)
    child.add_argument("target", choices=TARGETS)
    commands.add_parser("grant").add_argument("attempt", type=Path)
    return parser


def store_grant(attempt: Path, text: str) -> None:
    from scripts.swarm_v2 import broadcast_bridge

    if not text.strip():
        raise BootstrapError("no launch grant on standard input")
    broadcast_bridge.store_grant(broadcast_bridge.grant_path(attempt), text)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "render":
            materialize(args.attempt, args.target)
            return 0
        if args.command == "grant":
            store_grant(args.attempt, sys.stdin.read())
            return 0
        request = Request(
            root=args.root,
            attempt=args.attempt,
            templates=args.templates,
            profiles=_pairs(args.profile, "--profile"),
            interpreter=args.interpreter,
            accounts=_pairs(args.account, "--account"),
            endpoints=_pairs(args.endpoint, "--endpoint"),
            uid=args.uid,
            gid=args.gid,
            bundle=args.bundle,
        )
        print(_json(bootstrap(request)), end="")
    except BootstrapError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
