"""`agentihooks deps check|ensure` — the bundle's dev-environment dependencies, checked and installed before launch.

The manifest is ``<bundle>/deps.json``, read from the root bundle, then the shared bundle, then the user
bundle; a later entry replaces an earlier one with the same id. Each entry declares how to check
itself and, unless its kind is ``system``, how to install itself. A missing system dependency is only
reported: install it in a pane you open, where the operator only types the sudo password.
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hooks.context.profile_chain import layer_root
from scripts import claude_config, dependency_environment, mcp_daemon, tool_deps

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

KINDS = ("uv-tool", "npm", "pip", "claude-plugin", "system")
STAMP_TTL_SECONDS = 6 * 3600
FAILED_RETRY_SECONDS = 30 * 60
CHECK_TIMEOUT_SECONDS = 10
INSTALL_TIMEOUT_SECONDS = 600
EXIT_MISSING_SYSTEM = 4


_CHECK_CONTEXT: contextvars.ContextVar[dict[str, object]] = contextvars.ContextVar("deps_check_context", default={})
_INSTALL: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("deps_one_install", default=None)


@dataclass(frozen=True)
class Dep:
    id: str
    kind: str
    check: tuple[str, ...]
    install: tuple[str, ...] = ()
    present: bool = True
    required: bool = True
    affects_sessions: bool = False
    hint: str = ""


def parse(manifest: dict) -> list[Dep]:
    deps = []
    for raw in manifest.get("deps", []):
        if raw.get("kind") not in KINDS:
            raise ValueError(f"deps.json: {raw.get('id')!r} has kind {raw.get('kind')!r}; allowed: {', '.join(KINDS)}")
        if raw["kind"] != "system" and not raw.get("install"):
            raise ValueError(f"deps.json: {raw['id']!r} is installable but declares no install command")
        deps.append(
            Dep(
                id=raw["id"],
                kind=raw["kind"],
                check=tuple(raw["check"]),
                install=tuple(raw.get("install", ())),
                present=raw.get("state", "present") == "present",
                required=raw.get("required", True),
                affects_sessions=raw.get("affects_sessions", False),
                hint=raw.get("hint", ""),
            )
        )
    return deps


def manifest_path() -> Path | None:
    from scripts.install import _get_bundle_path

    bundle = _get_bundle_path()
    path = layer_root(bundle) / "deps.json" if bundle else None
    return path if path and path.is_file() else None


def user_manifest_path() -> Path | None:
    from scripts.install import _get_user_bundle_path

    user = _get_user_bundle_path()
    path = layer_root(user) / "deps.json" if user else None
    return path if path and path.is_file() else None


def shared_manifest_path() -> Path | None:
    from scripts.install import _get_shared_bundle_path

    shared = _get_shared_bundle_path()
    path = layer_root(shared) / "deps.json" if shared else None
    return path if path and path.is_file() else None


def manifest_paths() -> list[Path]:
    return [path for path in (manifest_path(), shared_manifest_path(), user_manifest_path()) if path]


def declared(paths: list[Path] | None = None) -> list[Dep]:
    merged: dict[str, Dep] = {}
    for path in manifest_paths() if paths is None else paths:
        merged.update({dep.id: dep for dep in parse(json.loads(path.read_text()))})
    return list(merged.values())


def fleet_plugins(bundle: Path | None, user: Path | None = None, shared: Path | None = None) -> list[str]:
    layers = [layer_root(root) for root in (bundle, shared, user) if root is not None]
    paths = [layer / "deps.json" for layer in layers if (layer / "deps.json").is_file()]
    return [dep.id for dep in declared(paths) if dep.kind == "claude-plugin" and dep.present]


def _stamp() -> Path:
    return mcp_daemon.state_dir() / "deps.stamp"


def installs_log() -> Path:
    return mcp_daemon.state_dir() / "deps-installs.jsonl"


def checks_log() -> Path:
    return mcp_daemon.state_dir() / "deps-checks.jsonl"


def _check_event(entry: dict[str, object]) -> None:
    try:
        path = checks_log()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as stream:
            stream.write(json.dumps({"ts": time.time(), "pid": os.getpid(), **_CHECK_CONTEXT.get(), **entry}) + "\n")
    except OSError:
        pass


def _fingerprint(*paths: Path) -> dict[str, str]:
    digest = hashlib.sha256()
    for path in paths:
        digest.update(str(path).encode())
        digest.update(path.read_bytes())
    manifest_digest = digest.hexdigest()
    tool_digest = hashlib.sha256()
    interpreter_digest = hashlib.sha256()
    search_path = dependency_environment.environment().get("PATH", "")
    deps = declared(list(paths))
    commands = {argv[0] for dep in deps for argv in (dep.check, dep.install) if argv}
    files: set[str] = set()
    for dep in deps:
        for arg in (*dep.check[1:], *dep.install[1:]):
            try:
                if Path(arg).is_file() and (
                    os.access(arg, os.X_OK) or Path(arg).suffix in {".py", ".sh", ".js", ".mjs", ".cjs"}
                ):
                    files.add(arg)
            except OSError:
                continue
    for command in sorted(commands | files | {sys.executable}):
        resolved = command if command in files else shutil.which(command, path=search_path)
        identity: tuple[object, ...] = (command, resolved)
        if resolved:
            try:
                path = Path(resolved).resolve()
                stat = path.stat()
                identity += (str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_mode)
            except OSError:
                identity += ("unreadable",)
        encoded = repr(identity).encode()
        digest.update(encoded)
        if command in commands or command in files:
            tool_digest.update(encoded)
        if command == sys.executable:
            interpreter_digest.update(encoded)
    return {
        "digest": digest.hexdigest(),
        "manifest": manifest_digest,
        "tools": tool_digest.hexdigest(),
        "interpreter": interpreter_digest.hexdigest(),
    }


def _sha(*paths: Path) -> str:
    return _fingerprint(*paths)["digest"]


def _cache_state(fingerprint: dict[str, str]) -> tuple[dict[str, Any], str]:
    try:
        stamp: dict[str, Any] = json.loads(_stamp().read_text())
    except FileNotFoundError:
        return {}, "missing"
    except (OSError, ValueError, TypeError):
        return {}, "invalid"
    if not isinstance(stamp, dict):
        return {}, "invalid"
    failed = stamp.get("failed")
    if not isinstance(failed, list) or not all(isinstance(item, str) for item in failed):
        return stamp, "invalid"
    if os.environ.get("AGENTIHOOKS_HIVE_ID") and stamp.get("hostname") != socket.gethostname():
        return stamp, "hostname"
    if stamp.get("manifest_sha") != fingerprint["digest"]:
        previous: dict[str, Any] = stamp.get("inputs", {})
        if isinstance(previous, dict):
            for component in ("manifest", "interpreter", "tools"):
                if previous.get(component) != fingerprint[component]:
                    return stamp, component
        return stamp, "inputs"
    try:
        age = time.time() - stamp.get("ok_at", 0)
        if age < 0:
            return stamp, "clock"
        return stamp, "fresh" if 0 <= age < STAMP_TTL_SECONDS else "expired"
    except (ValueError, TypeError):
        return stamp, "invalid"


def stamp_fresh(*paths: Path) -> bool:
    try:
        stamp = json.loads(_stamp().read_text())
        return (
            isinstance(stamp.get("failed"), list)
            and all(isinstance(item, str) for item in stamp["failed"])
            and (not os.environ.get("AGENTIHOOKS_HIVE_ID") or stamp.get("hostname") == socket.gethostname())
            and stamp.get("manifest_sha") == _sha(*paths)
            and 0 <= time.time() - stamp.get("ok_at", 0) < STAMP_TTL_SECONDS
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _run(argv: tuple[str, ...], timeout: float) -> bool:
    started = time.monotonic()
    exit_code: int | None = None
    try:
        result = subprocess.run(
            argv, capture_output=True, timeout=timeout, check=False, env=dependency_environment.environment()
        )
        if result.returncode == 0:
            return True
        reason, exit_code = "exit", result.returncode
    except subprocess.TimeoutExpired:
        reason = "timeout"
    except OSError:
        reason = "exec"
    except subprocess.SubprocessError:
        reason = "subprocess"
    _check_event(
        {
            "command": argv[0] if argv else "",
            "reason": reason,
            "exit_code": exit_code,
            "elapsed_seconds": time.monotonic() - started,
            "timeout_seconds": timeout,
        }
    )
    return False


def _tail(text: str, lines: int = 10) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _run_install(argv: tuple[str, ...], timeout: float) -> tuple[int, str]:
    try:
        result = subprocess.run(
            argv, capture_output=True, timeout=timeout, check=False, env=dependency_environment.install_environment()
        )
        return result.returncode, _tail(result.stderr.decode(errors="replace"))
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return -1, _tail(stderr) or f"timed out after {timeout}s"
    except OSError as exc:
        return -1, str(exc)


_NPM_LIST_GLOBAL: tuple[str, ...] = ("npm", "ls", "--global")


def _npm_packages(check: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    prefix_len = len(_NPM_LIST_GLOBAL)
    if check[:prefix_len] != _NPM_LIST_GLOBAL:
        return (), ()
    rest = check[prefix_len:]
    flags = tuple(token for token in rest if token.startswith("-"))
    packages = tuple(token for token in rest if not token.startswith("-"))
    return flags, packages


def satisfied(dep: Dep) -> bool:
    token = _CHECK_CONTEXT.set({**_CHECK_CONTEXT.get(), "id": dep.id, "present": dep.present})
    try:
        if dep.kind == "npm":
            flags, packages = _npm_packages(dep.check)
            if len(packages) > 1:
                prefix = (*_NPM_LIST_GLOBAL, *flags)
                results = [_run((*prefix, pkg), CHECK_TIMEOUT_SECONDS) for pkg in packages]
                return all(results) if dep.present else not any(results)
        return _run(dep.check, CHECK_TIMEOUT_SECONDS) == dep.present
    finally:
        _CHECK_CONTEXT.reset(token)


def _record(dep: Dep, ok: bool, *, exit_code: int = 0, stderr_tail: str = "") -> None:
    installs_log().parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": time.time(), "id": dep.id, "kind": dep.kind, "ok": ok, "affects_sessions": dep.affects_sessions}
    if not ok:
        entry["exit_code"] = exit_code
        entry["stderr_tail"] = stderr_tail
    with installs_log().open("a") as fh:
        fh.write(json.dumps(entry) + "\n")


def _fix(dep: Dep) -> tuple[bool, int, str]:
    exit_code, stderr_tail = _run_install(dep.install, INSTALL_TIMEOUT_SECONDS)
    ok = exit_code == 0 and satisfied(dep)
    _record(dep, ok, exit_code=exit_code, stderr_tail=stderr_tail)
    return ok, exit_code, stderr_tail


@contextlib.contextmanager
def _lock():
    path = mcp_daemon.state_dir() / "deps.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def refresh_codex_wrapper(caller: str) -> None:
    from scripts.targets import codex_target

    try:
        codex_target.refresh_wrapper()
    except Exception as exc:  # noqa: BLE001 - a broken bundle must not stop installs or a launch
        print(f"[agentihooks {caller}] hook wrapper refresh skipped: {exc}", file=sys.stderr)


def install_declared(*, quiet: bool) -> bool:
    specs = tool_deps.missing_here()
    if not specs:
        return False
    if not quiet:
        print(
            f"[agentihooks] deps: installing {', '.join(specs)} into the agentihooks tool environment", file=sys.stderr
        )
    try:
        tool_deps.install(specs, tool_deps.call, sys.executable)
    except RuntimeError as exc:
        if not quiet:
            print(f"[agentihooks] deps: {exc}", file=sys.stderr)
    return True


def _report_failure(dep: Dep, action: str, exit_code: int, stderr_tail: str, *, quiet: bool) -> None:
    if quiet:
        return
    print(
        f"[agentihooks] deps: {action} {dep.id} failed (argv={' '.join(dep.install)!r} exit={exit_code})",
        file=sys.stderr,
    )
    if stderr_tail:
        print(stderr_tail, file=sys.stderr)


def ensure(*, quiet: bool = False, force: bool = False) -> int:
    refresh_codex_wrapper("deps")
    missing_system = [
        dep
        for dep in _checked(install=True, quiet=quiet, force=force, caller="ensure")
        if dep.kind == "system" and dep.required
    ]
    for dep in missing_system:
        print(
            f"[agentihooks] deps: {dep.id} is missing: install it in a pane you open, the operator only types the "
            f"sudo password: {dep.hint}",
            file=sys.stderr,
        )
    return EXIT_MISSING_SYSTEM if missing_system else 0


@contextlib.contextmanager
def one_install() -> Iterator[None]:
    token = _INSTALL.set({})
    try:
        yield
    finally:
        _INSTALL.reset(token)


def _install_inputs(fingerprint: dict[str, str]) -> str:
    digest = hashlib.sha256(fingerprint["digest"].encode())
    for path, key in (
        (claude_config.claude_home() / "settings.json", None),
        (claude_config.claude_json(), "mcpServers"),
    ):
        try:
            content: Any = json.loads(path.read_text())
            digest.update(json.dumps(content if key is None else content.get(key), sort_keys=True).encode())
        except (OSError, ValueError, AttributeError) as exc:
            digest.update(type(exc).__name__.encode())
    return digest.hexdigest()


def _remember(inputs: str, *, clean: bool) -> None:
    shared = _INSTALL.get()
    if shared is not None:
        shared["inputs"] = inputs if clean else ""


def _checked(*, install: bool = False, quiet: bool = True, force: bool = False, caller: str = "checked") -> list[Dep]:
    paths = manifest_paths()
    if not paths:
        return []
    with _lock():
        deps = declared(paths)
        fingerprint = _fingerprint(*paths)
        inputs = {key: value for key, value in fingerprint.items() if key != "digest"}
        stamp, reason = _cache_state(fingerprint)
        fresh = not force and stamp_fresh(*paths)
        failed: set[str] = set(stamp.get("failed", [])) if fresh else set()
        now = time.time()
        observation: dict[str, object] = {
            "run_id": f"{os.getpid()}:{time.monotonic_ns()}",
            "pid": os.getpid(),
            "caller": caller,
            "force": force,
            "started_at": now,
            "digest_before": stamp.get("manifest_sha"),
            "digest_after": fingerprint["digest"],
            "inputs": inputs,
            "reason": "forced" if force else reason,
        }
        if fresh and (not failed or now - stamp.get("retry_at", stamp["ok_at"]) < FAILED_RETRY_SECONDS):
            _check_event({**observation, "event": "reuse", "failed": sorted(failed)})
            return [dep for dep in deps if dep.id in failed]
        install_inputs = _install_inputs(fingerprint)
        if force and (_INSTALL.get() or {}).get("inputs") == install_inputs:
            _check_event({**observation, "event": "reuse", "reason": "install", "failed": []})
            return []
        selected = [dep for dep in deps if dep.id in failed] if fresh else deps
        observation["run"] = "retry" if fresh else "full"
        if fresh:
            observation["reason"] = "retry"
        _check_event({**observation, "event": "start", "ts": now})
        changed = install and install_declared(quiet=quiet)
        for dep in selected:
            token = _CHECK_CONTEXT.set({"run_id": observation["run_id"], "caller": caller})
            try:
                ok = satisfied(dep)
                if not ok and install and dep.kind != "system":
                    action = "removing" if not dep.present else "installing"
                    if not quiet:
                        print(f"[agentihooks] deps: {action} {dep.id}", file=sys.stderr)
                    ok, exit_code, stderr_tail = _fix(dep)
                    changed = True
                    if not ok:
                        _report_failure(dep, action, exit_code, stderr_tail, quiet=quiet)
                _check_event(
                    {
                        "event": "dependency",
                        "run_id": observation["run_id"],
                        "pid": os.getpid(),
                        "id": dep.id,
                        "present": dep.present,
                        "satisfied": ok,
                    }
                )
            finally:
                _CHECK_CONTEXT.reset(token)
            if ok:
                failed.discard(dep.id)
            else:
                failed.add(dep.id)
        fingerprint = _fingerprint(*paths)
        _remember(
            install_inputs,
            clean=force and not changed and not failed and _install_inputs(fingerprint) == install_inputs,
        )
        record = {
            "manifest_sha": fingerprint["digest"],
            "inputs": {key: value for key, value in fingerprint.items() if key != "digest"},
            "ok_at": stamp["ok_at"] if fresh else now,
            "retry_at": time.time(),
            "failed": sorted(failed),
            "hostname": socket.gethostname(),
        }
        temporary = _stamp().with_suffix(".pending")
        temporary.write_text(json.dumps(record))
        temporary.replace(_stamp())
        _check_event(
            {
                **observation,
                "event": "finish",
                "digest_after": fingerprint["digest"],
                "inputs_after": record["inputs"],
                "checked": len(selected),
                "failed": sorted(failed),
            }
        )
        return [dep for dep in deps if dep.id in failed]


def checked() -> list[Dep]:
    missing = {dep.id for dep in _checked()}
    return [dep for dep in declared() if dep.id not in missing]


def unsatisfied() -> list[Dep]:
    from scripts.profiles import skills_cache

    missing = [
        Dep(id=f"skill:{path.name}", kind="skill", check=(), hint=f"damaged copy: {path}; run agentihooks init")
        for path in skills_cache.damaged()
    ]
    missing.extend(
        Dep(
            id=spec,
            kind="python",
            check=(),
            hint="declared in pyproject.toml but missing from the agentihooks tool environment; install it with "
            f"uv pip install --python {sys.executable} '{spec}'",
        )
        for spec in tool_deps.missing_here()
    )
    missing.extend(dep for dep in declared() if not satisfied(dep))
    return missing


def sync() -> int:
    repo = str(tool_deps.SOURCE)
    try:
        branch = tool_deps.call(["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"])
        if branch != "dev":
            print(f"deps sync: {repo} is on {branch}, not dev", file=sys.stderr)
            return 1
        installed = tool_deps.pull(repo, tool_deps.call, sys.executable)
    except RuntimeError as exc:
        print(f"deps sync: {exc}", file=sys.stderr)
        return 1
    if installed:
        print(f"deps sync: installed {', '.join(installed)} into the agentihooks tool environment")
    else:
        print("deps sync: pulled dev; declared dependencies unchanged")
    return 0


def swept(repo: str) -> int:
    from hooks.lifecycle import reinstall

    if not reinstall.swept(Path(repo)):
        return 1
    print("swept")
    return 0


def browser_build(*, check: bool) -> int:
    from scripts.profiles import browser, mcp_browser

    try:
        if not check:
            browser.install_missing_builds()
            mcp_browser.install_missing()
        missing = browser.missing_builds()
        mcp_missing = mcp_browser.missing()
    except RuntimeError as exc:
        print(f"deps browser: {exc}", file=sys.stderr)
        return 1
    for python in missing:
        print(f"deps browser: {python[0]} lacks its Chromium build")
    if mcp_missing:
        print("deps browser: the installed MCP package lacks its Chromium build")
    return 1 if missing or mcp_missing else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks deps")
    parser.add_argument("action", choices=["browser", "check", "ensure", "mark-changed", "swept", "sync"])
    parser.add_argument("repo", nargs="?", default="", help="swept: the checkout asked about")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--check", action="store_true", help="browser: report a missing Chromium build, install none")
    parser.add_argument("--reason", default="manual", help="mark-changed: what changed (recorded in the install log)")
    args = parser.parse_args(argv)
    if args.check and args.action != "browser":
        parser.error("--check goes with browser")
    if bool(args.repo) != (args.action == "swept"):
        parser.error("swept takes a checkout, and nothing else does")
    if args.action == "swept":
        return swept(args.repo)
    if args.action == "browser":
        return browser_build(check=args.check)
    if args.action == "ensure":
        return ensure(quiet=args.quiet)
    if args.action == "sync":
        return sync()
    if args.action == "mark-changed":
        _record(Dep(id=args.reason, kind="system", check=(), affects_sessions=True), ok=True)
        return 0
    missing = unsatisfied()
    for dep in missing:
        print(f"missing: {dep.id} ({dep.kind}){' — ' + dep.hint if dep.hint else ''}")
    print("deps: all satisfied" if not missing else f"deps: {len(missing)} unsatisfied")
    return 1 if missing else 0
