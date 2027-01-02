"""OpenAI Codex CLI target adapter.

Writes the Codex-shaped install surface (docs/reference/CODEX-COMPAT.md §5):

- ``~/.codex/config.toml`` — managed keys only, via tomlkit round-trip so
  operator hand-edits outside the managed key set survive every re-init
  (the TOML analogue of ``_preserve_personal_keys``).
- ``~/.codex/hooks.json`` + wrapper script — all supported lifecycle events
  routed to ``python -m hooks`` with ``AGENTIHOOKS_TARGET=codex``.
- ``~/.codex/AGENTS.md`` — persona: bundle CLAUDE.md ⊕ profile-chain
  CLAUDE.mds ⊕ compiled rules (codex has no rules dir) ⊕ CI manifesto.
- ``~/.agents/skills/`` — skills symlinks (open agent-skills standard dir).
- ``~/.codex/agents/`` — agents as Codex custom agent files.
- ``~/.codex/prompts/`` — never written; prompts an earlier install translated are removed.
- ``[mcp_servers.*]`` — MCP registration (stdio + http url; SSE entries are
  skipped with a warning until the server side exposes streamable HTTP).

Codex facts this file encodes are recorded in the docs/reference/CODEX-COMPAT.md
§10 evidence table.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from scripts import codex_status_line
from scripts.aicode_tokens import atomic_write
from scripts.local_secret import to_router
from scripts.targets._common import (
    LEGACY_MCP_SERVER_NAMES,
    MCP_SERVER_NAME,
    _atomic_write,
    _command_is_wrapper,
    _install_module,
    build_persona,
    claude_local_entries,
    clear_managed_mcp,
    copy_skills,
    drop_if_credentialed,
    has_env_reference,
    load_manifest,
    managed_mcp_names,
    migrate_legacy_mcp,
    reap_translated_commands,
    record_managed_mcp,
    scannable,
    skill_names_in,
    strip_persona,
    write_persona,
)
from scripts.targets.codex_doctor import compiled_home
from scripts.targets.codex_hook_trust import trusted_state
from scripts.targets.homes import agents_skills_home, codex_home

_MANAGED_HEADER = "<!-- managed-by: agentihooks — regenerate with: agentihooks init --target codex -->"
_MANAGED_FOOTER = "<!-- agentihooks:managed-end -->"
_LIMIT = "project_doc_max_bytes"


CODEX_HOOK_EVENTS = (
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Stop",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "PermissionRequest",
)

_NO_CONTEXT_EVENTS = frozenset({"Stop", "SubagentStop", "SessionEnd", "PreCompact", "PermissionRequest"})

_LOCAL_COMMANDS_MANIFEST = ".agentihooks-codex-local-commands.json"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_CREDENTIAL_KEYS = frozenset({"bearer_token_env_var", "env_http_headers", "http_headers"})


def signs_in_by_hand(entry: Mapping[str, Any]) -> bool:
    """A remote HTTP server that carries no credential of its own works only after an interactive OAuth sign-in."""
    if "url" not in entry or entry.keys() & _CREDENTIAL_KEYS:
        return False
    return urlsplit(str(entry["url"])).hostname not in _LOOPBACK_HOSTS


_REFERENCE_NAME = re.compile(r"\$\{?(\w+)")
LEGACY_WRAPPER = "agentihooks-hook.sh"
WINDOWS = os.name == "nt"


def _forward_env_references(entry: dict[str, Any]) -> None:
    """Codex passes env values literally: resolve ``${VAR}`` references.

    A reference that names the same variable as its key (``{"X": "${X}"}``)
    forwards natively through Codex's own ``env_vars`` — no subprocess
    shell needed on any platform. A reference that renames or composes a
    value still needs a shell to build it: ``bash -c`` where available,
    ``sh -c`` on Linux without bash, and ``cmd.exe /c`` on native Windows
    without bash.
    """
    env: dict[str, Any] = entry.get("env") or {}
    refs: dict[str, str] = {k: str(v) for k, v in env.items() if has_env_reference(str(v))}
    if not refs:
        return
    native_names: set[str] = set()
    renamed: dict[str, str] = {}
    for key, value in refs.items():
        whole = _WHOLE_REFERENCE.fullmatch(value)
        if whole and (whole.group(1) or whole.group(2)) == key:
            native_names.add(key)
        else:
            renamed[key] = value
    env_vars: set[str] = set(entry.get("env_vars") or [])
    if native_names:
        env_vars |= native_names
    if renamed:
        referenced: set[str] = {n for v in renamed.values() for n in _REFERENCE_NAME.findall(v)}
        env_vars |= referenced
        command = str(entry["command"])
        args: list[str] = [str(a) for a in entry.get("args", [])]
        shell = "bash" if shutil.which("bash") else ("sh" if sys.platform == "linux" else None)
        if shell:
            assigns = " ".join(f'{k}="{v.replace(chr(34), chr(92) + chr(34))}"' for k, v in renamed.items())
            entry["args"] = ["-c", f'{assigns} exec "$0" "$@"', command, *args]
            entry["command"] = shell
        else:
            assigns = " && ".join(f'set "{k}={v}"' for k, v in renamed.items())
            quoted_args = " ".join(f'"{a}"' for a in args)
            tail = f'"{command}"' + (f" {quoted_args}" if quoted_args else "")
            entry["args"] = ["/d", "/s", "/c", f"{assigns} && {tail}"]
            entry["command"] = "cmd.exe"
    if env_vars:
        entry["env_vars"] = sorted(env_vars)
    literal: dict[str, Any] = {k: v for k, v in env.items() if k not in refs}
    if literal:
        entry["env"] = literal
    else:
        entry.pop("env", None)


def codex_skills_home(environ: Mapping[str, str] | None = None) -> Path:
    """Where Codex skills go: a CODEX_HOME of its own keeps them, so they stay out of every other Codex on the machine."""
    env = os.environ if environ is None else environ
    if env.get("CODEX_HOME"):
        return codex_home(env) / "skills"
    return agents_skills_home()


def _stale_catalog_files() -> tuple[Path, Path]:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "codex_model_catalog.json", AGENTIHOOKS_HOME / "codex_context_highwater.json"


def _pretool_bootstrap() -> str:
    return """import importlib.util, os, runpy, sys, time
cause = ''
for attempt in range(3):
    try:
        os.chdir(sys.argv[1])
    except OSError:
        cause = 'hook folder is unavailable'
    else:
        try:
            spec = importlib.util.find_spec('hooks.__main__')
        except (ImportError, ValueError):
            spec = None
        cause = 'hooks package is unavailable' if spec is None else ''
    if not cause:
        break
    if attempt < 2:
        time.sleep(1)
if cause:
    sys.stderr.write('AgentiHooks: ' + cause + '; restore the installation and run agentihooks init --target codex.\\n')
    sys.exit(2)
try:
    runpy.run_module('hooks', run_name='__main__', alter_sys=True)
except ImportError as error:
    sys.stderr.write('AgentiHooks: hooks package cannot start (' + str(error.name or 'import error') + '); restore the installation and run agentihooks init --target codex.\\n')
    sys.exit(2)
"""


def _write_wrapper(wrapper: Path, text: str) -> None:
    if WINDOWS:
        _atomic_write(wrapper, text)
    else:
        atomic_write(wrapper, text.encode(), 0o755)


def wrapper_text(profile_env: dict[str, str], python_bin: str) -> str:
    root = str(_install_module().AGENTIHOOKS_ROOT)
    remedy = "AgentiHooks: hook Python cannot start; restore the installation and run agentihooks init --target codex."
    if WINDOWS:
        code = f"exec(bytes.fromhex('{_pretool_bootstrap().encode().hex()}'))"
        return (
            "@echo off\n"
            "rem managed-by: agentihooks, regenerate with: agentihooks init --target codex\n"
            + "".join(
                f'if not defined {key} set "{key}={value.replace("%", "%%")}"\n' for key, value in profile_env.items()
            )
            + 'set "AGENTIHOOKS_TARGET=codex"\n'
            + 'if not "%~1"=="PreToolUse" goto lifecycle\n'
            + "for /L %%A in (1,1,3) do (\n"
            + f'  "{python_bin}" -c "pass" >nul 2>&1 && goto pretool\n'
            + "  if not %%A==3 ping -n 2 127.0.0.1 >nul 2>&1\n"
            + ")\n"
            + f"echo {remedy} 1>&2\nexit /b 2\n"
            + ":pretool\n"
            + f'"{python_bin}" -c "{code}" "{root}"\n'
            + "exit /b %errorlevel%\n"
            + ":lifecycle\n"
            + f'cd /d "{root}"\n'
            + f'"{python_bin}" -m hooks\n'
        )
    python = shlex.quote(python_bin)
    return (
        "#!/usr/bin/env bash\n"
        "# managed-by: agentihooks — regenerate with: agentihooks init --target codex\n"
        "set -euo pipefail\n"
        + "".join(f'export {key}="${{{key}:={shlex.quote(value)}}}"\n' for key, value in profile_env.items())
        + 'if [[ "${1:-}" == PreToolUse ]]; then\n'
        + "  ready=false\n"
        + "  for attempt in 1 2 3; do\n"
        + f"    if {python} -c pass >/dev/null 2>&1; then ready=true; break; fi\n"
        + "    if [[ $attempt != 3 ]]; then sleep 1; fi\n"
        + "  done\n"
        + "  if [[ $ready != true ]]; then\n"
        + f"    printf '%s\\n' {shlex.quote(remedy)} >&2\n"
        + "    exit 2\n  fi\n"
        + f"  AGENTIHOOKS_TARGET=codex {python} -c {shlex.quote(_pretool_bootstrap())} {shlex.quote(root)}\n"
        + "  exit $?\nfi\n"
        + f"cd {shlex.quote(root)}\n"
        + f"AGENTIHOOKS_TARGET=codex exec {python} -m hooks\n"
    )


def _silent(_line: str) -> None:
    pass


def _wrapper_python(text: str) -> str | None:
    lines = text.splitlines()
    if WINDOWS:
        found = re.fullmatch(r'"([^"]+)" -m hooks', lines[-1]) if lines else None
        return found.group(1) if found else None
    words = shlex.split(lines[-1]) if lines else []
    return words[2] if words[:2] == ["AGENTIHOOKS_TARGET=codex", "exec"] and len(words) == 5 else None


def refresh_wrapper() -> bool:
    from scripts.native_settings import native_settings
    from scripts.profiles.render import operator_codex_home
    from scripts.scheduler.service import installed

    _i = _install_module()
    record = _i._global_record(_i._load_state(), "codex")
    wrapper = operator_codex_home() / wrapper_name()
    if not record.get("profile") or not wrapper.is_file():
        return False
    if not installed():
        return False
    name = record.get("settings_profile")
    overlay = _i._resolve_profile_dir(name) if name else None
    chain = _i._resolve_profile_chain(record["profile"])
    if not chain or (name and overlay is None):
        return False
    native = native_settings("codex", chain, (name, overlay) if overlay else None, say=_silent)
    current = wrapper.read_text()
    python_bin = _wrapper_python(current)
    if python_bin is None:
        return False
    text = wrapper_text(native["_agentihooks"]["env"], python_bin)
    if current == text:
        return False
    _write_wrapper(wrapper, text)
    return True


def _is_ours(group: object, wrapper: Path) -> bool:
    hooks = group.get("hooks") if isinstance(group, dict) else None
    return isinstance(hooks, list) and any(
        isinstance(h, dict) and _runs_wrapper(str(h.get("command")), wrapper) for h in hooks
    )


NOTIFY_ARGS = ["-m", "hooks.targets.notify_shim"]


def _is_own_notify(entry: object) -> bool:
    """True for the notify entry an install wrote, whatever its Python; an operator entry that wraps ours is his."""
    return isinstance(entry, list) and entry[1:] == NOTIFY_ARGS


def _runs_wrapper(command: str, wrapper: Path) -> bool:
    """True for a hook command that runs our wrapper, quoted, bare or through cmd.exe, or the bash wrapper an earlier install wrote."""
    command = command.removeprefix(WINDOWS_RUNNER)
    bare = command.removesuffix(" PreToolUse").strip('"')
    return _command_is_wrapper(bare, wrapper) or _command_is_wrapper(bare, wrapper.with_name(LEGACY_WRAPPER))


def wrapper_name() -> str:
    """The hook wrapper's file name: a batch file on Windows, which opens .sh files in a Git Bash window."""
    return "agentihooks-hook.cmd" if WINDOWS else LEGACY_WRAPPER


WINDOWS_RUNNER = "cmd.exe /d /c "


def hook_command(wrapper: Path, event: str = "") -> str:
    command = f'{WINDOWS_RUNNER}"{wrapper}"' if WINDOWS else str(wrapper)
    return f"{command} PreToolUse" if event == "PreToolUse" else command


def restore_hook_order(home: Path) -> list[str]:
    """Events whose agentihooks group drifted behind a foreign one; the hooks file is rewritten only when one did.

    Codex keys hook trust by group position, so this restores the order `init` writes and trusts the new positions.
    """
    path = (home / "hooks.json").resolve()
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    hooks = doc.get("hooks") if isinstance(doc, dict) else None
    if not isinstance(hooks, dict):
        return []
    wrapper = path.parent / wrapper_name()
    moved = []
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        ordered = sorted(groups, key=lambda g: not _is_ours(g, wrapper))
        if ordered != groups:
            hooks[event] = ordered
            moved.append(event)
    if moved:
        _atomic_write(path, json.dumps(doc, indent=2))
        trust_hooks(home)
        if path.parent != home.resolve():
            trust_hooks(path.parent)
    return moved


def trust_hooks(home: Path) -> int:
    import tomlkit

    path = home / "config.toml"
    doc = CodexAdapter._load_toml(path)
    if "hooks" not in doc:
        doc["hooks"] = tomlkit.table()
    if "state" not in doc["hooks"]:
        doc["hooks"]["state"] = tomlkit.table()
    state = doc["hooks"]["state"]
    changed = 0
    for key, value in trusted_state(home / "hooks.json", home / "hooks.json").items():
        if state.get(key, {}).get("trusted_hash") != value["trusted_hash"]:
            state[key] = {**state.get(key, {}), **value}
            changed += 1
    if changed:
        CodexAdapter._dump_toml(path, doc)
    return changed


_TOOL_FILTERS = ("enabled_tools", "disabled_tools")
_WHOLE_REFERENCE = re.compile(r"\$\{(\w+)(?::-)?\}|\$(\w+)")


_NATIVE_KEYS = (
    "env_vars",
    "env_http_headers",
    "bearer_token_env_var",
    "cwd",
    "startup_timeout_sec",
    "tool_timeout_sec",
    "enabled",
)


def _codex_stdio(name: str, spec: dict) -> dict:
    from hooks.secrets import scan as _scan_secrets

    _i = _install_module()
    entry: dict = {"command": spec["command"]}
    if spec.get("args"):
        entry["args"] = list(spec["args"])
    clean_env: dict = {}
    for ek, ev in dict(spec.get("env") or {}).items():
        ev_s = scannable(str(ev))
        hits = _scan_secrets(ev_s, mode="strict") if ev_s else []
        if hits:
            _i._cprint(
                f"  [!!] MCP '{name}' env var '{ek}' looks like a credential "
                f"({', '.join(hits)}) — dropped from config.toml. Export it in "
                "the shell environment instead of writing it to disk."
            )
            continue
        clean_env[ek] = ev
    if clean_env:
        entry["env"] = clean_env
        _forward_env_references(entry)
    return entry


def _codex_http(name: str, spec: dict) -> dict:
    """
    Claude expands ${VAR} in header values; codex sends them literally (gateway 401 on the raw placeholder).
    """
    from hooks.secrets import scan as _scan_secrets

    _i = _install_module()
    entry: dict = {"url": spec["url"]}
    clean_headers: dict = {}
    env_headers: dict = {}
    for hk, hv in dict(spec.get("headers") or {}).items():
        hv_s = str(hv)
        bearer = re.fullmatch(r"Bearer\s+\$\{?(\w+)\}?", hv_s)
        whole = _WHOLE_REFERENCE.fullmatch(hv_s)
        if hk.lower() == "authorization" and bearer:
            entry["bearer_token_env_var"] = bearer.group(1)
        elif whole:
            env_headers[hk] = whole.group(1) or whole.group(2)
        elif has_env_reference(hv_s):
            _i._cprint(
                f"  [!!] MCP '{name}' header '{hk}' uses a ${{VAR}}/$VAR reference inside a longer value — "
                "codex does not expand these; header dropped. Make the whole value one ${VAR} "
                "(mapped to env_http_headers) or an Authorization Bearer ${VAR} (mapped to bearer_token_env_var)."
            )
        elif hits := _scan_secrets(hv_s, mode="strict"):
            _i._cprint(
                f"  [!!] MCP '{name}' header '{hk}' looks like a credential "
                f"({', '.join(hits)}) — dropped from config.toml. Reference it via "
                "Authorization Bearer ${VAR} (mapped to bearer_token_env_var) "
                "instead of a literal value."
            )
        else:
            clean_headers[hk] = hv
    if clean_headers:
        entry["http_headers"] = clean_headers
    if env_headers:
        entry["env_http_headers"] = env_headers
    return entry


def _carry_native_keys(name: str, entry: dict[str, Any], spec: dict[str, Any]) -> None:
    """Keep the keys a spec already writes in codex form; Claude-shaped values win, credential-shaped ones drop."""
    from hooks.secrets import scan as _scan_secrets

    say: Callable[[str], None] = getattr(_install_module(), "_cprint")
    native = {key: spec[key] for key in _NATIVE_KEYS if spec.get(key) is not None}
    for key in list(native):
        if hits := _scan_secrets(json.dumps(native[key]), mode="strict"):
            say(
                f"  [!!] MCP '{name}' {key} looks like a credential ({', '.join(hits)}) — dropped from "
                "config.toml. Name an environment variable instead of writing its value."
            )
            del native[key]
    if "env_vars" in native:
        entry["env_vars"] = sorted({*native.pop("env_vars"), *entry.get("env_vars", [])})
    if "env_http_headers" in native:
        entry["env_http_headers"] = {**native.pop("env_http_headers"), **entry.get("env_http_headers", {})}
    for key, value in native.items():
        entry.setdefault(key, value)


def _carry_oauth(entry: dict[str, Any], spec: dict[str, Any]) -> None:
    """Carry a spec's ``oauth.client_id`` (Claude shape: ``oauth.clientId``) into the codex entry."""
    oauth = spec.get("oauth")
    if not isinstance(oauth, dict):
        return
    client_id = oauth.get("client_id") or oauth.get("clientId")
    if client_id:
        entry["oauth"] = {"client_id": client_id}


def codex_mcp_entry(name: str, spec: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """A declared (Claude-shaped) MCP server as its codex entry, or None and why it cannot mount."""
    from scripts.targets.mcp_platform import for_host

    selected = for_host(spec)
    if selected is None:
        return None, "Windows program unavailable on Linux"
    spec = selected
    if name == "agentihooks" and (spec.get("type") == "sse" or "hooks.mcp" in spec.get("args", [])):
        spec = {
            key: value
            for key, value in spec.items()
            if key not in {"type", "url", "command", "args", "env", "headers", "headersHelper"}
        } | _install_module()._build_mcp_config("codex")["mcpServers"][name]
    spec = to_router(spec)
    if drop_if_credentialed(name, spec, "config.toml"):
        return None, "credential-shaped literal in url, command or args"
    if spec.get("type") == "sse":
        _install_module()._cprint(
            f"  [!!] MCP '{name}' uses SSE — codex has no SSE transport; skipped. "
            "Expose a streamable-HTTP endpoint and re-run init."
        )
        return None, "codex has no SSE transport"
    entry: dict[str, Any]
    if spec.get("command"):
        entry = _codex_stdio(name, spec)
    elif spec.get("url"):
        entry = _codex_http(name, spec)
    else:
        return None, "no command or url"
    entry.update({key: list(spec[key]) for key in _TOOL_FILTERS if spec.get(key)})
    if spec.get("default_tools_approval_mode"):
        entry["default_tools_approval_mode"] = spec["default_tools_approval_mode"]
    if approvals := spec.get("tool_approvals"):
        entry["tools"] = {tool: {"approval_mode": mode} for tool, mode in approvals.items()}
    _carry_native_keys(name, entry, spec)
    _carry_oauth(entry, spec)
    return entry, ""


def repository_limit(cwd: Path, limit: int, fallback_names: Sequence[str] = ()) -> tuple[bool, str] | None:
    """Whether the instruction files Codex reads from the repository root down to *cwd* fit the limit together, or
    None when there are none."""
    from hooks.context.conditions import repo_root

    names = ("AGENTS.override.md", "AGENTS.md", *fallback_names)
    root = repo_root(cwd) or cwd
    folders = [folder for folder in (cwd, *cwd.parents) if folder.is_relative_to(root)]
    found = [next((folder / name for name in names if (folder / name).is_file()), None) for folder in folders]
    files = [path for path in found if path is not None]
    if not files:
        return None
    size = sum(path.stat().st_size for path in files)
    sign = "<=" if size <= limit else ">"
    return size <= limit, f"repository instruction files {size}B {sign} project_doc_max_bytes {limit}"


class CodexAdapter:
    """
    CODEX_HOOK_EVENTS: events supported by both codex hooks.json and our hook_manager dispatch.

    _NO_CONTEXT_EVENTS: events codex refuses additionalContext on — it warns per handler when the key is set on one
    of them ("this event cannot emit additionalContext").
    """

    name = "codex"
    markers: tuple[str, str] = (_MANAGED_HEADER, _MANAGED_FOOTER)

    def __init__(self) -> None:
        """
        Rules collected by install_features("rules", ...) and compiled into AGENTS.md by install_persona — the features
        loop runs first.
        """
        self._pending_rules: list[tuple[str, str, str]] = []
        self._written_mcp: set[str] = set()
        self._manual_sign_in = False

    def home(self) -> Path:
        return codex_home()

    def summary_counts(self) -> dict[str, int]:
        from scripts.init_reporter import installed_counts

        config = self._load_toml(self.home() / "config.toml")
        return installed_counts(config.get("mcp_servers", {}), agents_skills_home(), {})

    @staticmethod
    def _apply_managed(target: dict[str, Any], recorded: dict[str, Any], key: str, value: Any, label: str) -> None:
        """Write *value* unless the operator hand-edited that key since our last write; the status line is always
        written."""
        _i = _install_module()
        current = target.get(key)
        mandatory = label == codex_status_line.LABEL
        if mandatory and current is not None and current != value:
            _i._cprint(f"  [!!] config.toml '{label}' held another list: replaced, this list is mandatory")
        if mandatory or current is None or current == value or current == recorded.get(key):
            target[key] = value
            recorded[key] = list(value) if isinstance(value, list) else value
        else:
            _i._cprint(
                f"  [!!] config.toml '{label}' hand-set to {current!r} (managed value would be "
                f"{value!r}) — leaving operator value in place"
            )

    @staticmethod
    def _managed_sidecar(home: Path) -> Path:
        return home / ".agentihooks-managed.json"

    @classmethod
    def _take_managed(cls, home: Path, doc) -> dict:
        """Pop the in-file record earlier releases kept in *doc*; the sidecar record wins over it."""
        legacy = doc.pop("agentihooks", None)
        sidecar = cls._managed_sidecar(home)
        if sidecar.exists():
            with contextlib.suppress(ValueError):
                recorded = json.loads(sidecar.read_text())
                if isinstance(recorded, dict):
                    return recorded
        managed = legacy.get("managed") if isinstance(legacy, dict) else None
        return managed.unwrap() if isinstance(managed, dict) else {}

    def write_settings(self, native: dict[str, Any]) -> Path:
        """
        Drops a model_catalog_json that points at the stale pinned catalog: a pinned catalog limits codex to the
        models it lists.

        Native settings arrive already merged (base + bundle + profile chain). Everything else is authored natively
        (profiles/_base/config.base.toml plus each profile's .codex/config.overrides.toml) and arrives here already
        merged. Each key is applied under the managed-key record so a value the operator hand-edited since our last
        write is left alone.

        Nested tables (tui, features, …) merge key-by-key rather than being replaced wholesale: config.toml is a shared
        operator file, and replacing a table would silently drop settings we never wrote.

        Floor, applied after the merge: the hook layer is the entire guardrail surface, so it is never left off — not by
        a native file, not by a hand-edit.

        Notification degrade: codex has no Notification hook — the fixed `notify` mechanism (agent-turn-complete, JSON
        as argv[1]) is bridged into the normal Notification handler by the shim module.
        """
        _i = self._i = _install_module()
        home = self.home()
        home.mkdir(parents=True, exist_ok=True)

        config_path = home / "config.toml"
        doc = self._load_toml(config_path)
        stale = _stale_catalog_files()
        if doc.get("model_catalog_json") == str(stale[0]):
            del doc["model_catalog_json"]

        managed = self._take_managed(home, doc)
        for key, value in (native or {}).items():
            if key in ("agentihooks", "mcp_servers") or key.startswith("_"):
                continue
            if isinstance(value, dict):
                table = doc.setdefault(key, {})
                recorded_table = managed.setdefault(key, {})
                for sub, subvalue in value.items():
                    self._apply_managed(table, recorded_table, sub, subvalue, f"{key}.{sub}")
                continue
            self._apply_managed(doc, managed, key, value, key)

        doc.setdefault("features", {})["hooks"] = True

        python_bin = str(_i._detect_venv() or sys.executable)
        if "notify" not in doc or _is_own_notify(doc["notify"]):
            doc["notify"] = [python_bin, *NOTIFY_ARGS]

        self._dump_toml(config_path, doc)
        for path in stale:
            path.unlink(missing_ok=True)
        _atomic_write(self._managed_sidecar(home), json.dumps(managed, indent=2) + "\n")
        _i._cprint(f"[OK] Wrote managed keys into {config_path}")

        self._manual_sign_in = bool(native.get("_agentihooks", {}).get("mcpManualSignIn"))
        self._write_hooks_json(home, native.get("_agentihooks", {}).get("env", {}))
        if trusted := trust_hooks(home):
            _i._cprint(f"[OK] Trusted {trusted} Codex hook entries in {config_path}")
        return config_path

    def _write_hooks_json(self, home: Path, profile_env: dict[str, str] | None = None) -> None:
        """
        additionalContextLimit unset means codex spills any additionalContext over ~2500 tokens to disk and shows the
        model a preview; 0 disables spilling, which the project-context injection depends on.

        Preserve foreign matchers/hooks per event; replace only entries that point at our wrapper (identified by path).

        Ours first: codex keys hook trust by group position and herdr appends its group.

        Reap our own entries under events we no longer wire (e.g. a stale PostCompact from an earlier install) — foreign
        groups there survive.
        """
        _i = _install_module()
        wrapper = home / wrapper_name()
        _write_wrapper(wrapper, wrapper_text(profile_env or {}, str(_i._detect_venv() or sys.executable)))

        hooks_path = home / "hooks.json"

        def _entry(event: str) -> dict:
            hook = {"type": "command", "command": hook_command(wrapper, event)}
            if event not in _NO_CONTEXT_EVENTS:
                hook["additionalContextLimit"] = 0
            return {"hooks": [hook]}

        desired = {e: [_entry(e)] for e in CODEX_HOOK_EVENTS}

        existing: dict = {}
        if hooks_path.exists():
            try:
                existing = json.loads(hooks_path.read_text())
            except (json.JSONDecodeError, OSError):
                backup = hooks_path.with_suffix(f".json.bak.{datetime.now(timezone.utc):%Y%m%d%H%M%S}")
                shutil.copy2(hooks_path, backup)
                _i._cprint(f"  [!!] Unparseable hooks.json backed up → {backup}")
                existing = {}

        merged = existing.get("hooks", {}) if isinstance(existing.get("hooks"), dict) else {}
        for event, groups in desired.items():
            prior = merged.get(event, [])
            foreign = [
                g for g in prior if not any(_runs_wrapper(h.get("command", ""), wrapper) for h in g.get("hooks", []))
            ]
            merged[event] = groups + foreign
        for event in [e for e in merged if e not in desired]:
            foreign = [
                g
                for g in merged[event]
                if not any(_runs_wrapper(h.get("command", ""), wrapper) for h in g.get("hooks", []))
            ]
            if foreign:
                merged[event] = foreign
            else:
                del merged[event]
        text = json.dumps({"hooks": merged}, indent=2)
        if existing and hooks_path.read_text() == text:
            _i._cprint(f"[OK] {hooks_path} unchanged; existing Codex hook trust holds")
            return
        _atomic_write(hooks_path, text)
        _i._cprint(f"[OK] Wrote {hooks_path} ({len(CODEX_HOOK_EVENTS)} events)")

    def install_features(self, subdir: str, layers: list[tuple[str, Path]], filter_fn: Callable[[Path], bool]) -> None:
        """
        ~/.agents/skills is shared with the copilot target, which writes translated commands there as real directories.
        Clear any whose name a real skill now claims — the skill cache never replaces a folder it did not record, so
        otherwise this skill silently never installs.

        Codex has no auto-loaded rules dir — compile into AGENTS.md.

        Claude Code also loads what the operator placed in ~/.claude by hand; each feature carries those entries too,
        under names no layer ships.
        """
        _i = _install_module()
        local = claude_local_entries(subdir, layers, filter_fn)
        if subdir == "skills":
            reap_translated_commands(skill_names_in(layers, filter_fn), reason="a real skill now owns the name")
            copy_skills(layers, filter_fn, codex_skills_home(), self.name)
            self.install_local_skills(layers, filter_fn)
        elif subdir == "commands":
            self._reap_prompts()
            self._write_local_commands(local)
        elif subdir == "rules":
            collected: dict[str, tuple[str, str, str]] = {}
            for label, src in layers:
                if not src.is_dir():
                    continue
                for f in sorted(src.iterdir()):
                    if filter_fn(f):
                        try:
                            collected[f.name] = (label, f.name, f.read_text())
                        except OSError:
                            pass
            for f in local:
                with contextlib.suppress(OSError):
                    collected[f.name] = ("local", f.name, f.read_text())
            self._pending_rules = list(collected.values())
            _i._cprint(f"  [OK] {len(self._pending_rules)} rule(s) queued for AGENTS.md compilation")
        elif subdir == "agents":
            self._write_agents(layers, filter_fn, local)

    def install_local_skills(self, layers: list[tuple[str, Path]], filter_fn: Callable[[Path], bool]) -> None:
        """Copy the skills the operator placed in ~/.claude by hand, under an owner of their own."""
        from scripts.profiles import skills_cache

        names = [path.name for path in claude_local_entries("skills", layers, filter_fn)]
        placed = Path(getattr(_install_module(), "CLAUDE_HOME")) / "skills"
        skills_cache.sync(names, [placed], codex_skills_home(), f"{self.name}:local")

    def _reap_prompts(self) -> None:
        """Remove the prompts an earlier install translated; Codex 0.160 no longer reads ~/.codex/prompts."""
        _i = _install_module()
        prompts_dir = self.home() / "prompts"
        manifest_path = prompts_dir / ".agentihooks-manifest.json"
        if manifest_path.exists():
            try:
                for name in json.loads(manifest_path.read_text()):
                    (prompts_dir / name).unlink(missing_ok=True)
            except (json.JSONDecodeError, OSError):
                pass
            manifest_path.unlink()
            _i._cprint(f"  [RM] Removed translated prompts from {prompts_dir}")

    def _write_agents(
        self, layers: list[tuple[str, Path]], filter_fn: Callable[[Path], bool], local: list[Path]
    ) -> None:
        """
        agents/*.md → ~/.codex/agents/<stem>.toml, the Codex custom agent files Codex loads as spawnable roles.
        Tracked by a manifest: a later run removes the files it wrote and no longer ships, and an operator's own
        file of the same name wins.
        """
        import tomlkit

        from scripts.profiles.render import codex_agent_doc

        say: Callable[[str], None] = getattr(_install_module(), "_cprint")
        dst_dir = self.home() / "agents"
        manifest_path = dst_dir / ".agentihooks-manifest.json"
        previous = load_manifest(manifest_path)
        sources = {f.stem: f for _label, src in layers if src.is_dir() for f in sorted(src.iterdir()) if filter_fn(f)}
        sources.update({f.stem: f for f in local})
        written: list[str] = []
        for stem, src in sources.items():
            dst = dst_dir / f"{stem}.toml"
            if dst.exists() and dst.name not in previous:
                say(f"  [!!] {dst} exists and is not agentihooks-managed — skipping (operator file wins)")
                continue
            with contextlib.suppress(OSError):
                if doc := codex_agent_doc(src):
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    _atomic_write(dst, tomlkit.dumps(doc))
                    written.append(dst.name)
        for stale in set(previous) - set(written):
            (dst_dir / stale).unlink(missing_ok=True)
        if written or previous:
            _atomic_write(manifest_path, json.dumps(sorted(written)))
        say(f"  [OK] {len(written)} agent(s) written as Codex custom agents → {dst_dir}")

    def _write_local_commands(self, commands: list[Path]) -> None:
        """
        A hand-placed ~/.claude/commands file becomes ~/.agents/skills/<stem>/SKILL.md, a copy of the command: Codex
        skips a symlinked SKILL.md and one without frontmatter. Its own manifest, apart from the copilot translations.
        """
        say: Callable[[str], None] = getattr(_install_module(), "_cprint")
        dst_dir = codex_skills_home()
        manifest_path = dst_dir / _LOCAL_COMMANDS_MANIFEST
        previous = load_manifest(manifest_path)
        written: list[str] = []
        for src in commands:
            skill_dir = dst_dir / src.stem
            with contextlib.suppress(OSError):
                text = src.read_text()
                taken = (skill_dir.exists() or skill_dir.is_symlink()) and src.stem not in previous
                if taken or not text.startswith("---"):
                    continue
                skill_dir.mkdir(parents=True, exist_ok=True)
                _atomic_write(skill_dir / "SKILL.md", text)
                written.append(src.stem)
        for stale in set(previous) - set(written):
            shutil.rmtree(dst_dir / stale, ignore_errors=True)
        if written or previous:
            _atomic_write(manifest_path, json.dumps(sorted(written)))
        if written:
            say(f"  [OK] {len(written)} local command(s) written as skills → {dst_dir}")

    def install_persona(
        self,
        profile_dirs: list[tuple[str, Path]],
        profile_chain: list[str],
        bundle_dir: Path | None,
        user_dir: Path | None = None,
        shared_dir: Path | None = None,
    ) -> None:
        managed_text = build_persona(
            profile_dirs,
            profile_chain,
            bundle_dir,
            self._pending_rules,
            self.markers,
            {"shared bundle": shared_dir, "user bundle": user_dir},
            native=(".codex", "AGENTS.md"),
        )
        self.write_instructions(managed_text, profile_chain)

    def placed_rules(self) -> list[tuple[str, str, str]]:
        return self._pending_rules

    @staticmethod
    def _limit_for(text: str) -> int:
        return max(65536, int(len(text.encode()) * 1.25))

    def _wrote_limit(self, doc: Mapping[str, Any], managed: Mapping[str, Any]) -> bool:
        """
        Whether an install wrote the project_doc_max_bytes line *doc* holds. The record keeps the number an install
        wrote, or None for a value of the operator. An install before that record always wrote what it computed from
        the start file, so ask this before that file changes.
        """
        current = doc.get(_LIMIT)
        if current is None or _LIMIT in managed:
            return current is not None and current == managed[_LIMIT]
        start = self.home() / "AGENTS.md"
        before = start.read_text() if start.exists() else ""
        return self.markers[0] in before and current == self._limit_for(before)

    def _withdraw_limit(self, doc: dict[str, Any], managed: dict[str, Any]) -> list[str]:
        """Take the limit off the record, and off *doc* when an install wrote it. Returns the keys taken off *doc*."""
        ours = self._wrote_limit(doc, managed)
        managed.pop(_LIMIT, None)
        if not ours:
            return []
        del doc[_LIMIT]
        return [_LIMIT]

    def write_instructions(self, text: str, profile_chain: list[str], *, disclosed: bool = False) -> None:
        _i = _install_module()
        home = self.home()
        dst = home / "AGENTS.md"
        config_path = home / "config.toml"
        doc = self._load_toml(config_path)
        managed = self._take_managed(home, doc)
        ours = _LIMIT not in doc or self._wrote_limit(doc, managed)
        if disclosed:
            self._withdraw_limit(doc, managed)
            if _LIMIT in doc:
                managed[_LIMIT] = None
        text = write_persona(dst, text, *self.markers, max_bytes=32_768 if disclosed else None)
        if not disclosed:
            if ours:
                doc[_LIMIT] = self._limit_for(text)
            managed[_LIMIT] = doc[_LIMIT] if ours else None
        self._dump_toml(config_path, doc)
        _atomic_write(self._managed_sidecar(home), json.dumps(managed, indent=2) + "\n")
        _i._cprint(
            f"[OK] Wrote {dst} ({len(text.encode())} bytes; {len(profile_chain)} profile(s), "
            f"{len(self._pending_rules)} rule(s)); {_LIMIT}={doc.get(_LIMIT, 'default')} for repository instruction files"
        )

    def register_hooks_utils(self, profile_name: str) -> None:
        """
        Same transport resolver as the claude path — it reads AGENTIHOOKS_MCP_TRANSPORT and ~/.agentihooks/.env, which a
        bare os.environ["MCP_TRANSPORT"] read does not, so the two targets could otherwise disagree about whether the
        daemon is even in use.

        Reuse the claude-side builder rather than re-deriving the URL: it validates MCP_PORT and honours MCP_SCHEME (the
        daemon serves plaintext on its loopback bind, but an operator fronting it with TLS or moving it off loopback
        needs https) and picks the path per transport. Re-deriving it here is how this adapter shipped a hardcoded
        http:// that the claude path had already fixed. Codex takes the url alone — it infers the type itself.
        """
        built = _install_module()._build_mcp_config(self.name)["mcpServers"][MCP_SERVER_NAME]
        entry: dict[str, Any] = {"url": built["url"], "headers": built["headers"]}
        config_path = self.home() / "config.toml"
        doc = self._load_toml(config_path)
        table = doc.get("mcp_servers")
        if table is not None and migrate_legacy_mcp(table, self.name, str(config_path), entry.get("url")):
            self._dump_toml(config_path, doc)
        self.register_mcp({MCP_SERVER_NAME: entry})

    def register_mcp(self, servers: dict) -> None:
        """Merge a layer of MCP servers into [mcp_servers.*] in config.toml.

        Claude ``.mcp.json`` entries translate almost 1:1; SSE transports are
        skipped with a warning — codex has no SSE client (docs/reference/CODEX-COMPAT.md §7).
        """
        _i = _install_module()
        config_path = self.home() / "config.toml"
        doc = self._load_toml(config_path)
        table = doc.setdefault("mcp_servers", {})
        added: list[str] = []
        for name, spec in servers.items():
            entry, _ = codex_mcp_entry(name, dict(spec))
            if entry is None:
                continue
            if self._manual_sign_in and "enabled" not in entry and signs_in_by_hand(entry):
                previous: Any = table.get(name) or {}
                entry["enabled"] = bool(previous.get("enabled"))
            table[name] = entry
            added.append(name)
        self._dump_toml(config_path, doc)
        if added:
            self._written_mcp.update(added)
            record_managed_mcp(self.name, added)
            _i._cprint(f"  [OK] Codex MCP servers: {', '.join(added)}")

    def teardown(self) -> None:
        """
        hooks.json: strip our groups per event; foreign groups survive.

        Unparseable file may hold operator hooks mid-edit — preserve it rather than treating it as empty and deleting
        it.

        config.toml: keys still holding our recorded value are withdrawn; a hand-edited key is the operator's and stays.
        `notify` goes only if it still points at our shim. [features].hooks is left as-is — true with no hooks
        configured is inert, and the operator may run their own.

        No record (legacy install / hand-deleted table). These values carry no agentihooks fingerprint, so removing by
        name could revert a deliberate operator choice — warn instead, loudly: danger-full-access left behind is worth
        the operator's look.

        An MCP server with no record is removed only when its content proves it is ours — a name collision with the
        operator's own server must not delete their entry.
        """
        _i = _install_module()
        home = self.home()
        wrapper = home / wrapper_name()

        hooks_path = home / "hooks.json"
        if hooks_path.exists():
            try:
                doc = json.loads(hooks_path.read_text())
            except (json.JSONDecodeError, OSError):
                backup = hooks_path.with_suffix(f".json.bak.{datetime.now(timezone.utc):%Y%m%d%H%M%S}")
                shutil.move(str(hooks_path), str(backup))
                _i._cprint(f"  [!!] {hooks_path.name} unparseable — preserved at {backup.name}")
                doc = None
            merged = doc.get("hooks", {}) if isinstance(doc, dict) and isinstance(doc.get("hooks"), dict) else {}
            foreign_left = {}
            for event, groups in merged.items():
                groups = groups if isinstance(groups, list) else []
                foreign = [
                    g
                    for g in groups
                    if not any(_runs_wrapper(h.get("command", ""), wrapper) for h in g.get("hooks", []))
                ]
                if foreign:
                    foreign_left[event] = foreign
            if foreign_left:
                _atomic_write(hooks_path, json.dumps({"hooks": foreign_left}, indent=2))
                _i._cprint(f"  [RM] Removed agentihooks entries from {hooks_path} (operator hooks kept)")
            elif doc is not None:
                hooks_path.unlink()
                _i._cprint(f"  [RM] Removed {hooks_path}")
        wrapper.unlink(missing_ok=True)

        config_path = home / "config.toml"
        if config_path.exists():
            doc = self._load_toml(config_path)
            managed = self._take_managed(home, doc)
            removed_keys = self._withdraw_limit(doc, managed)
            for key in list(managed):
                if doc.get(key) == managed.get(key):
                    doc.pop(key, None)
                    removed_keys.append(key)
            if not managed and any(k in doc for k in ("approval_policy", "sandbox_mode")):
                _i._cprint(
                    "  [!!] no managed-key record — approval_policy/sandbox_mode "
                    "left as-is; review them (a torn-down bypass install would have set "
                    '"never"/"danger-full-access").'
                )
            self._managed_sidecar(home).unlink(missing_ok=True)
            notify = doc.get("notify")
            if isinstance(notify, list) and any("notify_shim" in str(part) for part in notify):
                doc.pop("notify", None)
            table = doc.get("mcp_servers")
            from scripts.targets._common import managed_mcp_names

            recorded_names = managed_mcp_names(self.name)
            removed = []
            if table is not None:
                for n in recorded_names:
                    if table.pop(n, None) is not None:
                        removed.append(n)
                for own in (MCP_SERVER_NAME, *LEGACY_MCP_SERVER_NAMES) if not recorded_names else ():
                    if own not in table:
                        continue
                    import tomlkit as _tomlkit

                    entry_text = _tomlkit.dumps({"e": table[own]})
                    if "hooks.mcp" in entry_text:
                        table.pop(own)
                        removed.append(own)
                    else:
                        _i._cprint(
                            f"  [!!] '{own}' in config.toml has no install record and "
                            "does not look agentihooks-managed — left in place; review it."
                        )
                if not len(table):
                    doc.pop("mcp_servers", None)
            self._dump_toml(config_path, doc)
            if removed_keys or removed:
                _i._cprint(
                    f"  [RM] Removed from {config_path}: " + ", ".join(removed_keys + [f"mcp:{n}" for n in removed])
                )
        clear_managed_mcp(self.name)

        strip_persona(home / "AGENTS.md", _MANAGED_HEADER, _MANAGED_FOOTER)

        self._reap_prompts()

    def post_install_reconcile(self, profile_chain: list[str], persisted_profile: str) -> None:
        """
        Prune only when this run wrote MCP servers and the full intended chain resolved — a transiently missing profile
        would otherwise shrink the written set and delete that profile's servers.
        """
        from scripts.profiles import installed_servers

        installed_servers.finish(self.name)
        say: Callable[[str], None] = getattr(_install_module(), "_cprint")
        missing = [p.strip() for p in persisted_profile.split(",") if p.strip() and p.strip() not in profile_chain]
        if missing or not self._written_mcp:
            if missing:
                say(f"  [--] Skipping codex MCP reconcile — profile(s) {', '.join(missing)} did not resolve")
            return
        managed = managed_mcp_names(self.name)
        stale = [n for n in managed if n not in self._written_mcp]
        config_path = self.home() / "config.toml"
        doc: Any = self._load_toml(config_path)
        table: Any = doc.get("mcp_servers")
        removed = [n for n in stale if table is not None and table.pop(n, None) is not None]
        if removed:
            self._dump_toml(config_path, doc)
            say(f"  [OK] Removed {len(removed)} codex MCP server(s) no longer shipped: {', '.join(removed)}")
        clear_managed_mcp(self.name)
        record_managed_mcp(self.name, sorted(self._written_mcp.intersection(managed)))

    def doctor(self) -> int:
        """Print codex-install health; return count of failed checks."""
        home = self.home()
        checks: list[tuple[bool, str]] = []

        config_path = home / "config.toml"
        doc = None
        if config_path.exists():
            try:
                import tomlkit

                doc = tomlkit.parse(config_path.read_text())
                checks.append((True, f"config.toml parses ({config_path})"))
            except Exception as exc:
                checks.append((False, f"config.toml unparseable: {exc}"))
        else:
            checks.append((False, "config.toml missing — run: agentihooks init --target codex"))

        if doc is not None:
            checks.append((bool((doc.get("features") or {}).get("hooks")), "[features] hooks = true"))
            servers = list((doc.get("mcp_servers") or {}).keys())
            checks.append((bool(servers), f"mcp_servers registered: {', '.join(servers) or 'NONE'}"))

        hooks_path = home / "hooks.json"
        wrapper = home / wrapper_name()
        if hooks_path.exists():
            try:
                hooks_doc = json.loads(hooks_path.read_text())
                events = list(hooks_doc.get("hooks", {}).keys())
                ours = sum(
                    1
                    for groups in hooks_doc.get("hooks", {}).values()
                    for g in groups
                    for h in g.get("hooks", [])
                    if _runs_wrapper(h.get("command", ""), wrapper)
                )
                checks.append(
                    (
                        ours >= len(CODEX_HOOK_EVENTS),
                        f"hooks.json wires {ours} agentihooks entries across {len(events)} events",
                    )
                )
            except json.JSONDecodeError as exc:
                checks.append((False, f"hooks.json unparseable: {exc}"))
        else:
            checks.append((False, "hooks.json missing"))
        checks.append((wrapper.exists() and os.access(wrapper, os.X_OK), f"hook wrapper executable ({wrapper})"))

        agents_md = home / "AGENTS.md"
        if agents_md.exists():
            checks.append((_MANAGED_HEADER in agents_md.read_text(), "AGENTS.md is agentihooks-managed"))
        else:
            checks.append((False, "AGENTS.md missing"))
        settings: Any = doc or {}
        limit_check = repository_limit(
            Path.cwd(),
            int(settings.get("project_doc_max_bytes", 32768)),
            settings.get("project_doc_fallback_filenames", ()),
        )
        if limit_check is not None:
            checks.append(limit_check)

        skills = codex_skills_home()
        n_skills = len(list(skills.iterdir())) if skills.is_dir() else 0
        checks.append((n_skills > 0, f"{n_skills} skill(s) in {skills}"))
        checks.extend(compiled_home(home, settings.get(_LIMIT), skills))

        failed = 0
        for ok, msg in checks:
            print(f"  [{'OK' if ok else '!!'}] {msg}")
            if not ok:
                failed += 1
        print(
            "  [--] Hook trust cannot be verified from outside codex — run /hooks in a "
            "codex session to confirm; untrusted hooks are SILENTLY skipped."
        )
        from scripts.swarm.store import APP_SERVER_TRANSPORT, LEGACY_TRANSPORT

        print(
            f"  [--] Codex inbox transport: swarm create stores {APP_SERVER_TRANSPORT}; roll a swarm back "
            f"with: agentihooks swarm <id> set codex-inbox-transport={LEGACY_TRANSPORT}"
        )
        return failed

    @staticmethod
    def _load_toml(path: Path):
        import tomlkit

        if path.exists():
            try:
                return tomlkit.parse(path.read_text())
            except Exception:
                backup = path.with_suffix(f".toml.bak.{datetime.now(timezone.utc):%Y%m%d%H%M%S}")
                shutil.copy2(path, backup)
                print(f"  [!!] Unparseable config.toml backed up → {backup}")
        import tomlkit

        return tomlkit.document()

    @staticmethod
    def _dump_toml(path: Path, doc) -> None:
        import tomlkit

        _atomic_write(path, tomlkit.dumps(doc))
