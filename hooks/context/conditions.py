"""Conditions — bundle and profile scripts run on matching tool calls.

Scripts live in ``<bundle>/.claude/conditions`` and
``<profile>/.claude/conditions``, named ``<step>-<matcher>-<name>[.async].<ext>``.
The filename is the whole configuration: a cached index keyed on directory
mtimes answers "which scripts fire for this call" without listing a directory.
A runtime store condition ends seven days after it is written (scripts.ttl);
a package, bundle or profile condition ends by its row in condition-ends.json, the package's own table keyed by
each file's short name (package_row_keys), a bundle or profile table by the full file name.
Reference: docs/hooks/conditions.md.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from hooks.context import gate_import, injection_trace, profile_chain, quarantine, refusal_trace, tool_matcher
from scripts import owned_exec
from scripts.aicode_tokens import atomic_write

STEPS = {"pre": "PreToolUse", "post": "PostToolUse", "stop": "Stop", "start": "SessionStart"}
_NO_MATCHER_STEPS = frozenset({"stop", "start"})
TOOL_STEPS = ("pre", "post")
_RUNNERS = {".sh": ["bash"], ".bash": ["bash"], ".py": [sys.executable]}
FILTER_SUFFIX = ".filter.yaml"
JUDGE, LEDGER_WRITE, INBOX_SEND = "judge", "ledger_write", "inbox_send"
SYNTHETIC_TOOLS = (JUDGE, LEDGER_WRITE, INBOX_SEND)
_INDEX_VERSION = 6
_FRESH_NS = 2_000_000_000
_CODE_ROOT = Path(__file__).resolve().parents[2]
_UNSET = object()
_MUST_ANSWER = re.compile(r"""^MUST_ANSWER ?= ?(["'])(.*?)\1""", re.MULTILINE)
_QUOTING = re.compile(r"""\\\n|[\\"']""")
_PLAIN_WORD = re.compile(r"[a-z0-9]+")


def is_ignored(filename: str) -> bool:
    return filename.startswith((".", "_")) or filename.endswith("~") or filename.lower().endswith(".md")


def parse_filename(filename: str) -> dict:
    """Parse ``<step>-<matcher>-<name>[.async].<ext>``; raises ``ValueError``."""
    stem, dot, ext = filename.rpartition(".")
    if not dot or not stem or not ext or "-" in ext:
        raise ValueError("missing file extension")
    is_async = stem.endswith(".async")
    if is_async:
        stem = stem[: -len(".async")]
    parts = stem.split("-")
    if parts[0].lower() in _NO_MATCHER_STEPS:
        if len(parts) != 2:
            event = STEPS[parts[0].lower()]
            raise ValueError(f"expected {parts[0].lower()}-<name>.<ext>: {event} has no tool to match")
        parts.insert(1, "any")
    if len(parts) < 3:
        raise ValueError("expected <step>-<matcher>-<name>.<ext>")
    step, name = parts[0].lower(), parts[-1]
    if step not in STEPS:
        raise ValueError(f"unknown step {parts[0]!r} (active steps: {', '.join(STEPS)})")
    if not name:
        raise ValueError("empty name")
    matcher = tool_matcher.parse("-".join(parts[1:-1])).token
    return {
        "step": step,
        "matcher": matcher,
        "name": name,
        "ext": "." + ext.lower(),
        "async": is_async,
        "key": f"{step}-{matcher}-{name.lower()}",
    }


def _cache_path(repo: Path | None = None) -> Path:
    from hooks.config import AGENTIHOOKS_HOME
    from hooks.targets import current_target

    profile = profile_chain.active_profile(profile_chain.read_state()) or ""
    key = f"{zlib.crc32('|'.join((str(_CODE_ROOT), str(repo or ''), profile)).encode()):08x}"
    return AGENTIHOOKS_HOME / "cache" / f"conditions-index.{current_target()}.{key}.json"


def runtime_dir() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "conditions"


TTL_FILE = ".ttl.json"


def _ttl_records(directory: Path) -> dict[str, int]:
    try:
        data: object = json.loads((directory / TTL_FILE).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(name): end for name, end in cast(dict[str, object], data).items() if isinstance(end, int)}


def runtime_ends(directory: Path) -> dict[str, int]:
    """Each runtime condition file's end in epoch milliseconds: its recorded ends_at, else seven days after the file
    was last written."""
    from scripts import ttl

    records = _ttl_records(directory)
    ends: dict[str, int] = {}
    try:
        names = os.listdir(directory)
    except OSError:
        return ends
    for name in names:
        path = directory / name
        if is_ignored(name) or not path.is_file():
            continue
        ends[name] = records.get(name, ttl.ends({"at": int(path.stat().st_mtime * 1000)}))
    return ends


ENDS_FILE = "condition-ends.json"
NOT_SHIPPED = ("runtime", "directory")
PACKAGE_ENDS_FILE = profile_chain.BUILT_IN_PROFILES / "package" / ENDS_FILE


def ends_table(directory: Path) -> Path | None:
    """The table of ends above a shipped condition folder, searched no higher than the repository that holds it."""
    for parent in directory.parents:
        if (parent / ENDS_FILE).is_file():
            return parent / ENDS_FILE
        if (parent / ".git").exists():
            return None
    return None


def short_name(filename: str) -> str:
    """A condition's name after its tools, with its extension: the package table's row key for *filename*."""
    meta = parse_filename(filename)
    return meta["name"] + meta["ext"]


def package_row_keys(filenames: list[str]) -> dict[str, str]:
    """Each package condition file's row key in its table of ends: its short name, the file's own full name instead
    where two files share one."""
    short: dict[str, str] = {}
    for filename in filenames:
        try:
            short[filename] = short_name(filename)
        except ValueError:
            short[filename] = filename
    counts: dict[str, int] = {}
    for key in short.values():
        counts[key] = counts.get(key, 0) + 1
    return {filename: filename if counts[key] > 1 else key for filename, key in short.items()}


def shipped_ends(directory: Path) -> dict[str, int]:
    """Each package, bundle or profile condition file's end in epoch milliseconds, from its row in the table of ends,
    else seven days after the file was last written. A table that cannot be read ends nothing, so a broken file never
    switches a guard off. The package's own table, shipped in git and scanned for an internal name, is keyed by
    ``package_row_keys``; a bundle or profile table keeps the full file name as its row's key."""
    from scripts import ttl

    table = ends_table(directory)
    try:
        rows: object = json.loads(table.read_text())["conditions"] if table else {}
        if not isinstance(rows, dict):
            return {}
        held = cast(dict[str, dict[str, Any]], rows)
        filenames = [path.name for path in directory.iterdir() if not is_ignored(path.name) and path.is_file()]
        keys = (
            package_row_keys(filenames) if table == PACKAGE_ENDS_FILE else dict(zip(filenames, filenames, strict=True))
        )
        return {
            filename: ttl.standing_end(
                held.get(keys[filename]) or {"at": int((directory / filename).stat().st_mtime * 1000)}
            )
            for filename in filenames
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _layer_ends(source: str, directory: Path) -> dict[str, int]:
    """The ends of a layer's files; a repository's own conditions carry none."""
    if source == "runtime":
        return runtime_ends(directory)
    return {} if source in NOT_SHIPPED else shipped_ends(directory)


def _record_ttl(directory: Path, updates: dict[str, int]) -> None:
    """Write the end records of the files still in *directory*, with *updates* applied."""
    records = {key: end for key, end in {**_ttl_records(directory), **updates}.items() if (directory / key).is_file()}
    _write_json(directory / TTL_FILE, records)


def _write_json(path: Path, record: Any) -> None:
    atomic_write(path, json.dumps(record).encode(), 0o600)


def expire_runtime(now_ms: int) -> list[str]:
    """Delete the runtime condition files whose end has come and return their names."""
    directory = runtime_dir()
    ended = sorted(name for name, end in runtime_ends(directory).items() if end <= now_ms)
    for name in ended:
        (directory / name).unlink(missing_ok=True)
    if ended:
        _record_ttl(directory, {})
    return ended


def repo_root(cwd: str | Path | None) -> Path | None:
    """The nearest ancestor of *cwd* holding ``.git`` (a worktree's ``.git`` file counts)."""
    if not cwd:
        return None
    start = Path(cwd)
    for directory in (start, *start.parents):
        if (directory / ".git").exists():
            return directory
    return None


def layer_dirs(state: dict, cwd: str | Path | None = None) -> tuple[list[tuple[str, Path]], list[Path]]:
    """Condition dirs in layer order, plus every profile-dir candidate probed to find them."""
    bundle = profile_chain.bundle_path(state)
    user = profile_chain.user_bundle_path(state)
    shared = profile_chain.shared_bundle_path(state)
    profile_csv = profile_chain.active_profile(state)
    linked = profile_chain.linked_profiles(state)
    layers: list[tuple[str, Path]] = [("package", profile_chain.BUILT_IN_PROFILES / "package" / "conditions")]
    if bundle is not None:
        layers.append(("bundle", profile_chain.layer_root(bundle) / ".claude" / "conditions"))
    if shared is not None:
        layers.append(("shared-bundle", profile_chain.layer_root(shared) / ".claude" / "conditions"))
    if user is not None:
        layers.append(("user-bundle", profile_chain.layer_root(user) / ".claude" / "conditions"))
    chain = profile_chain.profile_dirs(bundle, profile_csv, linked, user, shared)
    for name, profile_dir in profile_chain.unlayered(chain, (bundle, shared, user)):
        layers.append((f"profile:{name}", profile_dir / ".claude" / "conditions"))
    layers.append(("runtime", runtime_dir()))
    root = repo_root(cwd)
    if root is not None:
        layers.append(("directory", root / ".agentihooks" / "conditions"))
    probed = [
        path
        for _, paths in profile_chain.profile_candidates(bundle, profile_csv, linked, user, shared)
        for path in paths
    ]
    return layers, probed


def _remote_owner(repo: Path) -> str | None:
    """Owner segment of the origin remote; ``""`` when the repo has no remote."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if out.returncode not in (0, 1):
            return None
        url = out.stdout.strip()
    except FileNotFoundError:
        url = _config_origin(repo)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if url is None:
        return None
    if not url:
        return ""
    match = re.search(r"[:/]([^/:]+)/[^/]+?/?$", url)
    return match.group(1).lower() if match else None


def _config_origin(repo: Path) -> str | None:
    """Origin url read from the repo's own git config, for hosts that have no git binary."""
    marker = repo / ".git"
    try:
        gitdir = marker if marker.is_dir() else repo / marker.read_text().removeprefix("gitdir:").strip()
        if (gitdir / "commondir").is_file():
            gitdir = gitdir / (gitdir / "commondir").read_text().strip()
        lines = (gitdir / "config").read_text().splitlines()
    except (OSError, ValueError):
        return None
    section = url = ""
    for line in map(str.strip, lines):
        if line.startswith("["):
            section = line
        elif section == '[remote "origin"]' and line.partition("=")[0].strip() == "url":
            url = line.partition("=")[2].strip()
    return url


def directory_trust(repo: Path, state: dict) -> tuple[bool, str]:
    """Whether a repo's own conditions may run: no remote, or an owner the operator trusts."""
    from hooks.config import CONDITIONS_TRUSTED_OWNERS

    owners = {o.strip().lower() for o in CONDITIONS_TRUSTED_OWNERS.split(",") if o.strip()}
    if "*" in owners:
        return True, ""
    bundle = profile_chain.bundle_path(state)
    if bundle is not None:
        bundle_owner = _remote_owner(bundle)
    else:
        bundle_owner = (state.get("bundle") or {}).get("owner")
    if bundle_owner:
        owners.add(bundle_owner.lower())
    owner = _remote_owner(repo)
    if owner == "":
        return True, ""
    return owner in owners, owner or "unknown"


def _trusted_layers(layers: list[tuple[str, Path]], state: dict) -> tuple[list[tuple[str, Path]], dict]:
    kept, untrusted = [], {}
    for source, directory in layers:
        if source == "directory" and directory.is_dir():
            ok, owner = directory_trust(directory.parent.parent, state)
            if not ok:
                untrusted[str(directory)] = owner
                continue
        kept.append((source, directory))
    return kept, untrusted


def scan_layers(layers: list[tuple[str, Path]]) -> tuple[list[dict], list[dict]]:
    """(conditions in execution order, files that do not parse)."""
    by_key: dict[str, dict] = {}
    invalid: list[dict] = []
    now_ms = int(time.time() * 1000)
    for rank, (source, directory) in enumerate(layers):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        ends = _layer_ends(source, directory)
        for filename in names:
            path = directory / filename
            if is_ignored(filename) or not path.is_file() or ends.get(filename, now_ms + 1) <= now_ms:
                continue
            try:
                meta = parse_filename(filename)
            except ValueError as e:
                invalid.append({"path": str(path), "source": source, "error": str(e)})
                continue
            entry = {**meta, "file": filename, "path": str(path), "source": source, "rank": rank}
            by_key[meta["key"]] = {**entry, "ends": ends.get(filename)}
    entries = sorted(by_key.values(), key=lambda e: (e["rank"], e["file"]))
    for order, entry in enumerate(entries):
        entry["order"] = order
    return entries, invalid


def build_index(entries: list[dict]) -> dict:
    index = {step: {"any": [], "exact": {}, "mcp": [], "mcp_server": {}, "cli": {}} for step in STEPS}
    for entry in entries:
        bucket = index[entry["step"]]
        for alt in tool_matcher.parse(entry["matcher"]).alternatives:
            if alt.kind in ("any", "mcp"):
                bucket[alt.kind].append(entry)
            else:
                key = {"tool": "exact", "mcp_server": "mcp_server", "cli": "cli"}[alt.kind]
                bucket[key].setdefault(tool_matcher.spelled(alt.value), []).append(entry)
    return index


def _sig(path: Path) -> list[int]:
    try:
        st = os.stat(path)
    except OSError:
        return [-1]
    return [st.st_mtime_ns, st.st_size, st.st_ino]


def _fresh(sig: list[int], now_ns: int) -> bool:
    return sig[0] != -1 and now_ns - sig[0] < _FRESH_NS


def _unexpired(expires: object) -> bool:
    """Whether a cached index whose earliest live condition ends at `expires` still holds."""
    return not isinstance(expires, int | float) or expires > time.time() * 1000


def load_index(cwd: str | Path | None = None) -> dict:
    """The condition index, rebuilt only when state.json, a condition dir or a bundle.yml changed."""
    cache = _cache_path(repo_root(cwd))
    state_sig = _sig(profile_chain.state_path())
    try:
        cached = json.loads(cache.read_text())
    except (OSError, ValueError):
        cached = None
    if (
        isinstance(cached, dict)
        and cached.get("version") == _INDEX_VERSION
        and cached.get("state") == state_sig
        and all(Path(p).is_dir() == exists for p, exists in cached.get("probed", []))
        and all(_sig(Path(d)) == sig for d, sig in cached.get("dirs", []))
        and _unexpired(cast(dict[str, object], cached).get("expires"))
    ):
        return cached["index"]
    return _rebuild(cache, state_sig, cwd)


def _rebuild(cache: Path, state_sig: list[int], cwd: str | Path | None = None) -> dict:
    parsed = True
    try:
        text = profile_chain.state_path().read_text()
        state = json.loads(text) if text.strip() else {}
    except FileNotFoundError:
        state = {}
    except (OSError, ValueError):
        state, parsed = {}, False
    if not isinstance(state, dict):
        state, parsed = {}, False
    layers, probed = layer_dirs(state, cwd)
    entries, _invalid = scan_layers(_trusted_layers(layers, state)[0])
    index = build_index(entries)
    manifests = [root / profile_chain.BUNDLE_MANIFEST for _, root in profile_chain.bundle_roots(state)]
    shipped = [d for source, d in layers if source not in NOT_SHIPPED]
    tables = dict.fromkeys(table for d in shipped if (table := ends_table(d)))
    dirs = [(str(d), _sig(d)) for d in [*(d for _, d in layers), *manifests, *tables]]
    now_ns = time.time_ns()
    if parsed and not _fresh(state_sig, now_ns) and not any(_fresh(sig, now_ns) for _, sig in dirs):
        record = {
            "version": _INDEX_VERSION,
            "state": state_sig,
            "probed": [[str(p), p.is_dir()] for p in probed],
            "dirs": dirs,
            "index": index,
            "expires": min((entry["ends"] for entry in entries if entry["ends"] is not None), default=None),
        }
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            _write_json(cache, record)
        except OSError:
            pass
    return index


def matching(
    step: str,
    tool_name: str,
    tool_input: dict | None,
    index: dict | None = None,
    cwd: str | Path | None = None,
) -> list[dict]:
    bucket = (index if index is not None else load_index(cwd)).get(step)
    if not bucket:
        return []
    name = tool_matcher.spelled((tool_name or "").lower())
    found = list(bucket["any"]) + bucket["exact"].get(name, [])
    if name.startswith("mcp__"):
        found += bucket["mcp"] + bucket["mcp_server"].get("mcp__" + name.split("__")[1], [])
    if name == "bash" and bucket["cli"]:
        for head in tool_matcher.command_heads(str((tool_input or {}).get("command") or "")):
            found += bucket["cli"].get(head, [])
    unique = {entry["path"]: entry for entry in found}
    return sorted(unique.values(), key=lambda e: e["order"])


def _command(entry: dict) -> list[str] | None:
    runner = _RUNNERS.get(entry["ext"])
    if runner:
        return [*runner, entry["path"]]
    if os.access(entry["path"], os.X_OK):
        return [entry["path"]]
    return None


def _env(entry: dict, step: str, payload: dict) -> dict[str, str]:
    from hooks.targets import current_target

    env = dict(os.environ)
    env.update(
        {
            "AH_STEP": step,
            "AH_EVENT": STEPS[step],
            "AH_TOOL_NAME": str(payload.get("tool_name") or ""),
            "AH_TOOL_USE_ID": str(payload.get("tool_use_id") or ""),
            "AH_SESSION_ID": str(payload.get("session_id") or ""),
            "AH_CWD": str(payload.get("cwd") or ""),
            "AH_TRANSCRIPT_PATH": str(payload.get("transcript_path") or ""),
            "AH_PERMISSION_MODE": str(payload.get("permission_mode") or ""),
            "AH_TARGET": current_target(),
            "AH_CONDITION": entry["file"],
            "AH_CONDITION_SOURCE": entry["source"],
        }
    )
    return env


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _is_filter(entry: dict) -> bool:
    return entry["file"].lower().endswith(FILTER_SUFFIX)


def _run_filter(entry: dict, step: str, payload: dict, timeout: float) -> dict:
    from hooks.filters import runner

    box: dict = {}

    def work() -> None:
        try:
            box["run"] = runner.run(entry, step, payload)
        except Exception as error:
            box["run"] = {"error": f"filter crashed: {error}"}

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    return box.get("run") or {"error": f"timed out after {timeout:g}s"}


def execute(entry: dict, step: str, payload: dict, timeout: float) -> dict:
    """Run one condition; never raises."""
    if _is_filter(entry):
        return _run_filter(entry, step, payload, timeout)
    cmd = _command(entry)
    if cmd is None:
        return {"error": "no runner for the extension and the file is not executable"}
    cwd = payload.get("cwd") or None
    if cwd and not os.path.isdir(cwd):
        cwd = None
    try:
        argv, environment = owned_exec.command(cmd, kind="bounded-child", env=_env(entry, step, payload), stdio=False)
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=environment,
            start_new_session=True,
            text=True,
            errors="replace",
        )
    except (OSError, ValueError) as e:
        return {"error": str(e)}
    try:
        stdout, stderr = proc.communicate(json.dumps(payload), timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            proc.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        return {"error": f"timed out after {timeout:g}s"}
    return {"returncode": proc.returncode, "stdout": stdout, "stderr": stderr}


def _run_detached(entry: dict, step: str, payload: dict, timeout: float) -> None:
    result = execute(entry, step, payload, timeout)
    if result.get("error") or result.get("returncode"):
        sys.stderr.write(f"[condition] {entry['file']}: {result.get('error') or result.get('stderr', '').strip()}\n")


def _run_all(entries: list[dict], step: str, payload: dict) -> list[dict]:
    from hooks.config import CONDITIONS_MAX_PARALLEL, CONDITIONS_TIMEOUT_SEC

    if len(entries) == 1 or CONDITIONS_MAX_PARALLEL == 1:
        return [execute(entry, step, payload, CONDITIONS_TIMEOUT_SEC) for entry in entries]
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(CONDITIONS_MAX_PARALLEL, len(entries))) as pool:
        return list(pool.map(lambda entry: execute(entry, step, payload, CONDITIONS_TIMEOUT_SEC), entries))


def _run_chained(entries: list[dict], step: str, payload: dict) -> list[dict]:
    from hooks.config import CONDITIONS_TIMEOUT_SEC

    runs, patch = [], {}
    for entry in entries:
        current = {**payload, "tool_input": {**payload["tool_input"], **patch}} if patch else payload
        run = execute(entry, step, current, CONDITIONS_TIMEOUT_SEC)
        rewritten = _parse_stdout(run["stdout"]).get("tool_input") if run.get("returncode") == 0 else None
        if isinstance(rewritten, dict):
            patch.update(rewritten)
        runs.append(run)
    return runs


def _run_synchronous(entries: list[dict], step: str, payload: dict) -> list[dict]:
    chained = [entry for entry in entries if step == "pre" and _is_filter(entry)]
    if len(chained) < 2:
        return _run_all(entries, step, payload)
    rest = [entry for entry in entries if not _is_filter(entry)]
    runs = dict(zip(map(id, chained), _run_chained(chained, step, payload)))
    if rest:
        runs.update(zip(map(id, rest), _run_all(rest, step, payload)))
    return [runs[id(entry)] for entry in entries]


@dataclass
class StepResult:
    contexts: list[str] = field(default_factory=list)
    input_patch: dict = field(default_factory=dict)
    input_writers: list[str] = field(default_factory=list)
    output: Any = _UNSET
    output_writers: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def decision(self) -> str | None:
        return next((d for d in ("deny", "ask", "allow") if d in self.decisions), None)


def _parse_stdout(stdout: str) -> dict:
    text = (stdout or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    return {"context": text}


def _shape_output(payload: dict, value: Any) -> Any:
    tool_name = str(payload.get("tool_name") or "")
    if tool_name.startswith("mcp__"):
        return value
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and tool_name == "Bash":
        response = payload.get("tool_response")
        return {**(response if isinstance(response, dict) else {}), "stdout": value, "stderr": ""}
    return _UNSET


def _log_failure(entry: dict, reason: str) -> None:
    from hooks.common import log
    from hooks.observability import otel

    log("condition failed", {"condition": entry["path"], "reason": reason})
    otel.emit_event("agentihooks.condition.failed", {"condition": entry["file"], "reason": reason[:200]})


def _failed(entry: dict, reason: str, result: StepResult) -> None:
    _log_failure(entry, reason)
    result.contexts.append(f"[condition {entry['file']}] failed ({reason}) — skipped")


def _texts(value: object) -> str:
    if isinstance(value, dict):
        value = list(cast(dict[str, object], value).values())
    if isinstance(value, list):
        return " ".join(map(_texts, cast(list[object], value)))
    return str(value)


def must_answer(entry: dict[str, Any], payload: dict[str, Any]) -> bool:
    """Whether the condition's file assigns MUST_ANSWER and the call holds one of the words it names, or it names none."""
    said = _MUST_ANSWER.search(gate_import.read_condition(Path(entry["path"])))
    if not said:
        return False
    words = _PLAIN_WORD.findall(said[2].lower())
    call = f"{payload.get('tool_name')} {_texts(payload.get('tool_input'))}"
    return not words or not set(words).isdisjoint(_PLAIN_WORD.findall(_QUOTING.sub("", call).lower()))


def _unanswered(
    entry: dict[str, Any], run: dict[str, Any], step: str, payload: dict[str, Any], result: StepResult
) -> None:
    """Refuse the call when the condition must answer it, else skip the condition."""
    reason = run.get("error") or f"exit {run.get('returncode')}: {(run.get('stderr') or '').strip()[:300]}"
    if step != "pre" or not must_answer(entry, payload):
        _failed(entry, reason, result)
        return
    _log_failure(entry, reason)
    refusal = f"must answer before this call runs and gave no answer ({reason}), so the call is refused; send it again"
    result.decisions.append("deny")
    result.reasons.append(f"[condition {entry['file']}] {refusal}")
    refusal_trace.condition(payload, entry["file"], step, refusal, refuses=_will_refuse(step, "deny"))


def _will_refuse(step: str, decision: str) -> bool:
    """Whether decision at step will really leave the hook stopped or changed, the only case worth tracing."""
    if decision == "allow" or step == "start":
        return False
    from hooks.targets.capabilities import honors_allow_ask, supports_output_rewrite

    if step == "post":
        return decision == "deny" and supports_output_rewrite()
    if decision == "ask":
        return step == "pre" and not honors_allow_ask()
    return True


def merge(step: str, payload: dict, runs: list[tuple[dict, dict]]) -> StepResult:
    result = StepResult()
    for entry, run in runs:
        label = entry["file"]
        code = run.get("returncode")
        if run.get("error") or code not in (0, 2):
            gate_import.report(entry, run, payload)  # pyright: ignore[reportUnknownArgumentType]
            _unanswered(entry, run, step, payload, result)
            continue
        if code == 2:
            result.decisions.append("deny")
            result.reasons.append(f"[condition {label}] {(run.get('stderr') or '').strip() or 'blocked'}")
            refusal_trace.condition(payload, label, step, run.get("stderr") or "", refuses=_will_refuse(step, "deny"))
            continue
        out = _parse_stdout(run.get("stdout", ""))
        session = str(payload.get("session_id") or "")
        if out.get("context") and quarantine.keep(
            session, "condition", [label], lambda f: [f], lambda f: out["context"]
        ):
            result.contexts.append(f"[condition {label}]\n{out['context']}")
            locator = {"layer": entry.get("source", ""), "file": entry.get("path", "")}
            injection_trace.record(session, "condition", label, out["context"], locator)
        if step == "pre" and isinstance(out.get("tool_input"), dict):
            result.input_patch.update(out["tool_input"])
            result.input_writers.append(label)
        if step == "post" and "tool_output" in out:
            shaped = _shape_output(payload, out["tool_output"])
            if shaped is _UNSET:
                _failed(entry, "tool_output must be an object for this tool", result)
            else:
                result.output = shaped
                result.output_writers.append(label)
        if out.get("decision") in ("allow", "ask", "deny"):
            result.decisions.append(out["decision"])
            refusal_trace.condition(
                payload, label, step, out.get("reason") or "", refuses=_will_refuse(step, out["decision"])
            )
            if out.get("reason"):
                result.reasons.append(f"[condition {label}] {out['reason']}")
    if len(result.output_writers) > 1:
        from hooks.common import log

        log("conditions: several conditions replaced the output; last one wins", {"writers": result.output_writers})
    return result


def run_step(step: str, payload: dict) -> StepResult | None:
    """Run every condition matching this call. None when nothing matched."""
    from hooks.config import CONDITIONS_ENABLED, CONDITIONS_TIMEOUT_SEC

    if not CONDITIONS_ENABLED:
        return None
    entries = matching(
        step, str(payload.get("tool_name") or ""), payload.get("tool_input") or {}, cwd=payload.get("cwd") or None
    )
    if not entries:
        return None
    detached = [entry for entry in entries if entry["async"]]
    if detached:
        from hooks._async import fork_and_call

        for entry in detached:
            fork_and_call(
                _run_detached,
                entry,
                step,
                payload,
                CONDITIONS_TIMEOUT_SEC,
                timeout_sec=int(CONDITIONS_TIMEOUT_SEC) + 5,
                task_name=f"condition:{entry['file']}",
            )
    synchronous = [entry for entry in entries if not entry["async"]]
    if not synchronous:
        return None
    return merge(step, payload, list(zip(synchronous, _run_synchronous(synchronous, step, payload))))


@dataclass
class PreEffect:
    contexts: list[str]
    block: str | None = None
    rewrite: dict | None = None
    decision: str | None = None
    reason: str = ""


def pre_effect(payload: dict) -> PreEffect | None:
    result = run_step("pre", payload)
    if result is None:
        return None
    from hooks.targets.capabilities import applies_input_rewrite, honors_allow_ask

    effect = PreEffect(contexts=list(result.contexts))
    decision = result.decision
    reason = "\n".join(result.reasons)
    if decision == "ask" and not honors_allow_ask():
        decision = "deny"
        reason = reason or "a condition asked for confirmation and this harness cannot prompt"
    if decision == "deny":
        effect.block = reason or "blocked by a condition"
        return effect
    if not honors_allow_ask():
        decision = None
    if result.input_patch:
        writers = ", ".join(result.input_writers)
        if not applies_input_rewrite():
            effect.contexts.append(f"[conditions] input rewrite by {writers} dropped: this harness cannot apply it")
        elif decision is None and payload.get("permission_mode") == "auto":
            effect.contexts.append(
                f"[conditions] input rewrite by {writers} dropped: in auto mode "
                'a rewriting condition must return "decision": "allow" or "ask"'
            )
        else:
            effect.rewrite = {**(payload.get("tool_input") or {}), **result.input_patch}
            effect.contexts.append(f"[conditions] tool input rewritten by {writers}")
    effect.decision = decision
    effect.reason = reason
    return effect


@dataclass
class PostEffect:
    contexts: list[str]
    hook_fields: dict = field(default_factory=dict)
    top_fields: dict = field(default_factory=dict)


def post_effect(payload: dict) -> PostEffect | None:
    result = run_step("post", payload)
    if result is None:
        return None
    from hooks.targets.capabilities import supports_output_rewrite

    effect = PostEffect(contexts=list(result.contexts))
    blocked = result.decision == "deny"
    reason = "\n".join(result.reasons) or "blocked by a condition"
    if supports_output_rewrite():
        if result.output is not _UNSET:
            effect.hook_fields["updatedToolOutput"] = result.output
        if blocked:
            effect.top_fields = {"decision": "block", "reason": reason}
    else:
        if result.output_writers:
            writers = ", ".join(result.output_writers)
            effect.contexts.append(f"[conditions] output rewrite by {writers} dropped: this harness cannot apply it")
        if blocked:
            effect.contexts.append(reason)
    return effect


def stop_block(payload: dict) -> str | None:
    """The reason a stop condition gives for keeping the agent working; None lets the stop through."""
    result = run_step("stop", payload)
    if result is None or result.decision != "deny":
        return None
    return "\n".join(result.reasons) or "blocked by a condition"


@dataclass
class StartEffect:
    contexts: list[str]


def start_effect(payload: dict) -> StartEffect | None:
    """Context a start condition adds at SessionStart; it can never deny or rewrite."""
    result = run_step("start", payload)
    if result is None:
        return None
    return StartEffect(contexts=list(result.contexts))


_CONDITION_TOOL = re.compile(r"(?:agentihooks|hooks[-_]utils).*condition_(?:set|clear)$", re.IGNORECASE)
_EDIT_TOOL = re.compile(
    r"Write|Edit|MultiEdit|NotebookEdit|mcp__serena__(?:replace_\w+|insert_\w+|rename_symbol|safe_delete_symbol)"
)
_PATH_KEYS = ("file_path", "notebook_path", "path", "relative_path", "paths_include_glob")
_CONDITION_FOLDER = re.compile(r"(?:\.claude|\.agentihooks|profiles/package)/+conditions(?![\w.-])")
_ENTERED_FOLDER = (
    re.compile(r"\b(?:cd|pushd)\s+\S*?(?:\.claude|\.agentihooks|profiles/package)"),
    re.compile(r"[;&|]"),
    re.compile(r"\bconditions(?![\w.-])"),
)
_READ_ONLY_HEADS = frozenset(
    {
        "ls",
        "cat",
        "head",
        "tail",
        "grep",
        "rg",
        "wc",
        "stat",
        "file",
        "jq",
        "less",
        "diff",
        "tree",
        "cd",
        "echo",
        "agentihooks",
        "sed",
        "nl",
        "cut",
        "tr",
        "printf",
        "printenv",
        "date",
        "basename",
        "dirname",
        "realpath",
        "readlink",
        "sha256sum",
        "md5sum",
        "true",
        "test",
        "for",
        "done",
        "fi",
        "find",
    }
)
_READ_ONLY_GIT = frozenset(
    {
        "add",
        "commit",
        "status",
        "log",
        "diff",
        "show",
        "push",
        "ls-files",
        "blame",
        "fetch",
        "branch",
        "rev-parse",
        "ls-tree",
        "cat-file",
        "grep",
    }
)
_GIT_SUBCOMMAND = re.compile(r"\bgit\s+(?:(?:-C\s+\S+|--no-pager)\s+)*([^\s;&|)'\"]+)")
_WRITE_OPTION = re.compile(r"\s-(?:delete|exec|execdir|ok|okdir|fprint0?|fprintf|fls)\b")
_COMMAND_PART = re.compile(r"[^|;&\n]+(?:[;\n][wW]\s)?")
_WRITING_WORDS = (
    (re.compile(r"\bagentihooks\b"), re.compile(r"\sswarm\s"), re.compile(r"\spublish\b")),
    (re.compile(r"\bsed\b"), re.compile(r"\s-[a-zA-Z]*i|\s--in-place|[\s'\"/;}0-9$][wW]\s")),
)
_HARMLESS_REDIRECT = re.compile(r"\d*>&\d+|&?\d*>\s*/dev/null")
_WORD = r"""(?:[^\s;&|<>()'"`\\]|\\.|"[^"]*"|'[^']*')+"""
_REDIRECT = re.compile(rf">>?\|?\s*({_WORD})")
_UNQUOTE = re.compile(r"""\\(.)|["']""")
_CD_TARGET = re.compile(rf"(?:^|[;&|(\n])\s*(?:cd|pushd)\s+({_WORD})")
_CAT_HEREDOC = re.compile(
    r"((?:^|[;&|(])[ \t]*(?:cat|tee)\b[^\n;&|]*?)<<-?[ \t]*(['\"]?)(\w+)\2([^\n]*)\n.*?^[ \t]*\3[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
MASTER_ONLY = (
    "BLOCKED: a swarm engineer, ci, planner, dispatcher or reviewer does not set conditions; send the master what "
    "you need with agentihooks msg send master@{slug}."
)
HIVE_REFUSAL = (
    "a hive is configured and hives load conditions only from the root bundle in git, never from the runtime "
    "store, a shared or user bundle or a linked profile: link the root bundle with 'agentihooks init --bundle "
    "<bundle path>', set the condition again with scope global, then commit and push it"
)


class ConditionError(ValueError):
    pass


def _git_out(directory: Path, *args: str) -> str:
    try:
        out = subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip()


def _unquoted(text: str) -> str:
    return _UNQUOTE.sub(lambda m: m.group(1) or "", text)


def _expand(token: str, base: str | None) -> Path | None:
    """*token* as an absolute path, or None when a variable or an unknown directory hides it."""
    token = re.sub(r"^\$\{?HOME\}?(?=/|$)", "~", _unquoted(token))
    if "$" in token:
        return None
    token = os.path.expanduser(token)
    if not os.path.isabs(token):
        if base is None:
            return None
        token = os.path.join(base, token)
    return Path(os.path.normpath(token))


def _in_condition_folder(path: Path) -> bool:
    real = path.resolve()
    named = any(_CONDITION_FOLDER.search(str(place)) for place in (path, real))
    return named or real.is_relative_to(runtime_dir().resolve())


def _in_order(text: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    """Whether each pattern matches after the first match of the one before it, in one pass over *text*."""
    at = 0
    for pattern in patterns:
        found = pattern.search(text, at)
        if found is None:
            return False
        at = found.end()
    return True


def _names_condition_folder(text: str) -> bool:
    entered = any(_in_order(line, _ENTERED_FOLDER) for line in text.split("\n"))
    return entered or bool(_CONDITION_FOLDER.search(text)) or str(runtime_dir()) in text


def _has_write_option(command: str) -> bool:
    parts = _COMMAND_PART.findall(command.replace("\\\n", " "))
    return bool(_WRITE_OPTION.search(command)) or any(_in_order(p, words) for p in parts for words in _WRITING_WORDS)


def _edits_condition(tool_input: dict[str, Any], cwd: str | None) -> bool:
    paths = [str(tool_input[key]) for key in _PATH_KEYS if tool_input.get(key)]
    paths += [str(path) for path in tool_input.get("file_paths") or []]
    if not paths:
        return _names_condition_folder(json.dumps(tool_input))
    places = [_expand(path, cwd) for path in paths]
    return any(map(_names_condition_folder, paths)) or any(place and _in_condition_folder(place) for place in places)


def _read_only_shell(command: str, cwd: str | None) -> bool:
    """Whether every program in *command* only reads, commits or pushes, and no redirect lands in a condition folder."""
    stripped = _HARMLESS_REDIRECT.sub("", command)
    targets: list[str] = _REDIRECT.findall(stripped)
    if stripped.count(">") - stripped.count(">>") != len(targets) or _has_write_option(command):
        return False
    entered = [None if target == "-" else _expand(target, cwd) for target in _CD_TARGET.findall(command)]
    bases = [cwd, *(str(place) if place else None for place in entered)]
    if any(place is None or _in_condition_folder(place) for t in targets for place in (_expand(t, b) for b in bases)):
        return False
    subcommands = set(_GIT_SUBCOMMAND.findall(command))
    heads = tool_matcher.command_heads(command)
    return heads - {"git"} <= _READ_ONLY_HEADS and ("git" not in heads or subcommands <= _READ_ONLY_GIT)


def _shell_writes_condition(command: str, cwd: str | None) -> bool:
    command = _CAT_HEREDOC.sub(lambda m: m.group(1) + m.group(4), command)
    plain = _unquoted(command)
    here = Path(cwd) if cwd else None
    beside = here is not None and (
        _in_condition_folder(here) or ("conditions" in plain and _in_condition_folder(here / "conditions"))
    )
    named = _names_condition_folder(command) or _names_condition_folder(plain)
    return (beside or named) and not _read_only_shell(command, cwd)


QUICK_MASTER_ONLY = (
    'BLOCKED: only a master sets conditions; send the master what you need with agentihooks quick send master "<text>".'
)


def _master_only(slug: str) -> str:
    return MASTER_ONLY.format(slug=slug)


def _quick_master(session_id: str | None = None) -> bool:
    """Whether this session holds the master seat of a quick swarm, which has no swarm task to show it."""
    from scripts.quick import member
    from scripts.quick.layout import MASTER

    found = member.find(os.environ)
    return bool(found and found.seat.seat == MASTER and (not session_id or found.seat.session_id == session_id))


def _worker_lane(environ: Mapping[str, str]) -> bool:
    """Whether *environ* binds a swarm worker lane: engineer, ci, planner, dispatcher or reviewer. A master, slave or
    expert lane, an unbound session and an unrecognised lane all answer False."""
    from scripts.swarm.naming import MASTER_KINDS, TYPES

    lane = environ.get("AGENTIHOOKS_SWARM_LANE")
    return bool(environ.get("AGENTIHOOKS_SWARM")) and lane in TYPES and lane not in (*MASTER_KINDS, "expert")


def write_guard(
    tool_name: str, tool_input: dict[str, Any] | None, session_id: str, cwd: str | None = None
) -> str | None:
    """The refusal when a swarm worker session reaches the condition tools or writes a condition folder."""
    from hooks.context.master_coding import is_master

    given = tool_input or {}
    if tool_name == "Bash":
        changes = _shell_writes_condition(str(given.get("command")), cwd or None)
    elif _EDIT_TOOL.fullmatch(tool_name):
        changes = _edits_condition(given, cwd or None)
    else:
        changes = bool(_CONDITION_TOOL.search(tool_name))
    if not changes or is_master(session_id):
        return None
    if os.environ.get("AGENTIHOOKS_QUICK_SWARM") and not os.environ.get("AGENTIHOOKS_SWARM"):
        return None if _quick_master(session_id) else QUICK_MASTER_ONLY
    return _master_only(os.environ.get("AGENTIHOOKS_SWARM", "")) if _worker_lane(os.environ) else None


def require_master() -> None:
    """Raise ConditionError when the agent process behind this call binds a swarm worker lane (engineer, ci, planner,
    dispatcher, reviewer) or a quick swarm seat that is not its master. Every master, slave, expert and quick swarm
    master passes, and so does a session with no swarm binding and a caller this server cannot identify at all: the
    PreToolUse hook in the caller's own session already refuses a worker lane before its tool call reaches here.

    The shared MCP server serves every session, so there the agent is the process that opened the connection; a header
    that claims a lane proves nothing.
    """
    from hooks.context.account_sessions import agent_pid
    from hooks.context.broadcast import live_session_ids
    from hooks.context.master_coding import is_master
    from hooks.context.swarm_pin import IDENTITY, unpin
    from hooks.mcp._session import env_fallback_allowed

    if env_fallback_allowed():
        unpin()
        if is_master() or _quick_master() or any(map(is_master, live_session_ids(agent_pid()))):
            return
        if os.environ.get("AGENTIHOOKS_QUICK_SWARM") and not os.environ.get("AGENTIHOOKS_SWARM"):
            raise ConditionError(QUICK_MASTER_ONLY)
        if _worker_lane(os.environ):
            raise ConditionError(_master_only(os.environ.get("AGENTIHOOKS_SWARM", "")))
        return
    from hooks.mcp._peer import caller_pid, environment, holds_master_seat, holds_quick_seat

    if holds_master_seat():
        return
    pid = caller_pid()
    if not pid:
        return
    if holds_quick_seat(pid):
        raise ConditionError(QUICK_MASTER_ONLY)
    launched = environment(pid, IDENTITY)
    if _worker_lane(launched):
        raise ConditionError(_master_only(launched.get("AGENTIHOOKS_SWARM", "")))


_LANGUAGES = {
    "bash": (".sh", "#!/usr/bin/env bash\n", 0o755),
    "python": (".py", "#!/usr/bin/env python3\n", 0o755),
    "filter": (FILTER_SUFFIX, "", 0o644),
}
_SCOPES = ("global", "shared", "user", "profile", "directory")


def _check_filter(script: str, run_async: bool) -> None:
    import yaml

    from hooks.filters import schema

    if run_async:
        raise ConditionError("a filter runs in process and cannot be async")
    try:
        schema.parse(yaml.safe_load(script))
    except yaml.YAMLError:
        raise ConditionError("invalid filter: the body is not YAML") from None
    except schema.FilterSchemaError as error:
        raise ConditionError(f"invalid filter: {error}") from None


def _with_filter_settings(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """Each filter entry with its mode, action and max_rounds; filters whose body fails the schema go to invalid."""
    from hooks.filters import schema

    kept: list[dict] = []
    invalid: list[dict] = []
    for entry in entries:
        if entry["file"].lower().endswith(FILTER_SUFFIX):
            try:
                spec = schema.load(entry["path"])
            except ValueError as error:
                invalid.append({"path": entry["path"], "source": entry["source"], "error": str(error)})
                continue
            entry = {**entry, "filter": {"mode": spec.mode, "action": spec.action, "max_rounds": spec.max_rounds}}
        kept.append(entry)
    return kept, invalid


def misspelled(entry: dict) -> dict | None:
    for alt in tool_matcher.parse(entry["matcher"]).alternatives:
        if alt.kind != "tool" or alt.value in SYNTHETIC_TOOLS:
            continue
        close = difflib.get_close_matches(alt.value, SYNTHETIC_TOOLS, cutoff=0.8)
        if close:
            error = f"unknown tool {alt.value!r}: did you mean the synthetic tool {close[0]!r}?"
            return {"path": entry["path"], "source": entry["source"], "error": error}
    return None


def inventory(cwd: str | Path | None = None) -> dict:
    state = profile_chain.read_state()
    layers, _probed = layer_dirs(state, cwd)
    _kept, untrusted = _trusted_layers(layers, state)
    entries, invalid = scan_layers([(s, d) for s, d in layers if str(d) not in untrusted])
    entries, broken = _with_filter_settings(entries)
    invalid += broken + [found for found in map(misspelled, entries) if found]
    described = []
    for source, directory in layers:
        described.append(
            {
                "source": source,
                "path": str(directory),
                "exists": directory.is_dir(),
                "count": sum(1 for e in entries if e["path"].startswith(f"{directory}/")),
                "untrusted_owner": untrusted.get(str(directory)),
            }
        )
    return {"layers": described, "conditions": entries, "invalid": invalid, "synthetic_tools": list(SYNTHETIC_TOOLS)}


_NEVER_ON_A_HIVE = {"runtime": "runtime store", "user-bundle": "user bundle", "shared-bundle": "shared bundle"}
_HIVE_ENV_NAMES = ("AGENTIHOOKS_HIVE_ID", "AGENTIHOOKS_HIVE_URL", "SWARM_HIVE_ID")
_REMOTE_DEFAULTS = ("dev", "main", "master")


def hive_configured() -> bool:
    """Whether a hive is configured here.

    A hive id or URL in the environment, a saved hive env file, or a valid seeded hive id counts.
    """
    from hooks.config import AGENTIHOOKS_HOME
    from scripts.hive.registry import HIVE_ID

    if any(os.environ.get(name) for name in _HIVE_ENV_NAMES) or (AGENTIHOOKS_HOME / "hive.env").exists():
        return True
    try:
        record: object = json.loads((AGENTIHOOKS_HOME / "installation.json").read_text())
    except (OSError, ValueError):
        return False
    seeded = cast(dict[str, object], record).get("hive_id") if isinstance(record, dict) else None
    return isinstance(seeded, str) and bool(HIVE_ID.fullmatch(seeded))


def _root_bundle_repo() -> str:
    """The git top level of the root bundle, or an empty string when no root bundle is linked."""
    layer, directory = target_dir("global")
    if layer != "bundle":
        return ""
    return _git_out(next(p for p in (directory, *directory.parents) if p.is_dir()), "rev-parse", "--show-toplevel")


def _layer_reason(source: str, path: Path) -> str:
    """Why a hive never loads the *source* layer at *path*, or an empty string when it clones that layer from git."""
    if source in ("bundle", "directory"):
        return ""
    if source.startswith("profile:"):
        root = _root_bundle_repo()
        return "" if root and path.resolve().is_relative_to(Path(root).resolve()) else "linked profile"
    return _NEVER_ON_A_HIVE.get(source, source)


def _remote_default(directory: Path) -> str:
    """origin's default branch as a remote tracking ref, or an empty string when the checkout has none."""
    head = _git_out(directory, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    candidates = (head, *(f"origin/{branch}" for branch in _REMOTE_DEFAULTS))
    return next((ref for ref in candidates if ref and _git_out(directory, "rev-parse", "--verify", "--quiet", ref)), "")


def _git_reason(path: Path) -> str:
    """Why a hive cannot load *path* from git, or an empty string when origin's default branch carries it."""
    directory, name = path.parent, path.name
    if _git_out(directory, "rev-parse", "--is-inside-work-tree") != "true":
        return "not in a git checkout"
    if not _git_out(directory, "ls-files", "--", name):
        return "not committed"
    if _git_out(directory, "status", "--porcelain", "--", name):
        return "uncommitted changes"
    remote = _remote_default(directory)
    if not remote:
        return "no default branch on origin"
    last = _git_out(directory, "log", "-1", "--format=%H", "--", name)
    if _git_out(directory, "diff", "--name-only", remote, "--", name) or _git_out(
        directory, "rev-list", "-n1", last, "--not", remote
    ):
        return "not pushed to the default branch"
    return ""


def local_only(found: dict[str, Any]) -> list[dict[str, Any]]:
    """Active conditions of an ``inventory()`` that a hive never loads, each with the ``reason``."""
    entries: list[dict[str, Any]] = found["conditions"]
    listed: list[dict[str, Any]] = []
    for entry in entries:
        path = Path(entry["path"])
        if path.resolve().is_relative_to(profile_chain.BUILT_IN_PROFILES.resolve()):
            continue
        reason = _layer_reason(entry["source"], path) or _git_reason(path)
        if reason:
            listed.append({**entry, "reason": reason})
    return listed


def target_dir(scope: str, profile: str = "", cwd: str | Path | None = None) -> tuple[str, Path]:
    state = profile_chain.read_state()
    if scope == "global":
        bundle = profile_chain.bundle_path(state)
        return (
            ("bundle", profile_chain.layer_root(bundle) / ".claude" / "conditions")
            if bundle
            else ("runtime", runtime_dir())
        )
    if scope == "user":
        user = profile_chain.user_bundle_path(state)
        if user is None:
            raise ConditionError("scope 'user' needs a linked user bundle")
        return "user-bundle", profile_chain.layer_root(user) / ".claude" / "conditions"
    if scope == "shared":
        shared = profile_chain.shared_bundle_path(state)
        if shared is None:
            raise ConditionError("scope 'shared' needs a linked shared bundle")
        return "shared-bundle", profile_chain.layer_root(shared) / ".claude" / "conditions"
    if scope == "profile":
        chain = profile_chain.profile_dirs(
            profile_chain.bundle_path(state),
            profile_chain.active_profile(state),
            profile_chain.linked_profiles(state),
            profile_chain.user_bundle_path(state),
            profile_chain.shared_bundle_path(state),
        )
        if not chain:
            raise ConditionError("no active profile chain")
        match = next((pair for pair in chain if pair[0] == profile), None) if profile else chain[0]
        if match is None:
            raise ConditionError(f"profile {profile!r} is not in the active chain {[n for n, _ in chain]}")
        return f"profile:{match[0]}", match[1] / ".claude" / "conditions"
    if scope == "directory":
        root = repo_root(cwd or os.getcwd())
        if root is None:
            raise ConditionError("scope 'directory' needs a working directory inside a git repository")
        return "directory", root / ".agentihooks" / "conditions"
    raise ConditionError(f"scope must be one of {', '.join(_SCOPES)}")


_STAGED: ContextVar[list[Path]] = ContextVar("condition_files_staged")


@contextmanager
def _dropping_staged() -> Generator[None]:
    """Remove a file staged inside that was never moved; a code rule keeps the move itself out of any block."""
    kept = _STAGED.set([])
    try:
        yield
    finally:
        for tmp in _STAGED.get():
            tmp.unlink(missing_ok=True)
        _STAGED.reset(kept)


@_dropping_staged()
def create_condition(
    *,
    step: str,
    matcher: str,
    name: str,
    script: str,
    language: str = "bash",
    scope: str = "global",
    profile: str = "",
    cwd: str | Path | None = None,
    run_async: bool = False,
    replace: bool = False,
) -> dict[str, str]:
    if language not in _LANGUAGES:
        raise ConditionError(f"language must be one of {', '.join(_LANGUAGES)}")
    if not re.fullmatch(r"[A-Za-z0-9_]+", name or ""):
        raise ConditionError("name may use letters, digits and '_' only")
    if not (script or "").strip():
        raise ConditionError("script is empty")
    if language == "filter":
        _check_filter(script, run_async)
    ext, shebang, mode = _LANGUAGES[language]
    head = step if step in _NO_MATCHER_STEPS and matcher in ("", "any") else f"{step}-{matcher}"
    filename = f"{head}-{name}{'.async' if run_async else ''}{ext}"
    try:
        meta = parse_filename(filename)
    except ValueError as e:
        raise ConditionError(str(e)) from e
    layer, directory = target_dir(scope, profile, cwd)
    if hive_configured() and _layer_reason(layer, directory):
        raise ConditionError(HIVE_REFUSAL)
    path = directory / filename
    if path.exists() and not replace:
        raise ConditionError(f"{path} exists; pass replace=true to overwrite it")
    directory.mkdir(parents=True, exist_ok=True)
    body = script if script.startswith("#!") else shebang + script
    tmp = path.with_name(f".{filename}.{secrets.token_hex(4)}.tmp")
    _STAGED.get().append(tmp)
    tmp.write_text(body if body.endswith("\n") else body + "\n")
    tmp.chmod(mode)
    os.replace(tmp, path)
    if layer == "runtime":
        from scripts import ttl

        _record_ttl(directory, {filename: ttl.ends_at(int(time.time() * 1000))})
    return {"path": str(path), "layer": layer, "file": filename, "step": meta["step"], "matcher": meta["matcher"]}


def remove_condition(*, file: str, scope: str = "", cwd: str | Path | None = None) -> dict[str, str]:
    state = profile_chain.read_state()
    layers, _probed = layer_dirs(state, cwd)
    found = [(source, directory / file) for source, directory in layers if (directory / file).is_file()]
    if scope:
        layer = target_dir(scope, cwd=cwd)[0] if scope != "profile" else None
        found = [pair for pair in found if (pair[0] == layer if layer else pair[0].startswith("profile:"))]
    if not found:
        raise ConditionError(f"no condition file named {file!r} in the active layers")
    if len(found) > 1:
        raise ConditionError(f"{file!r} exists in several layers {[s for s, _ in found]}; pass scope")
    source, path = found[0]
    path.unlink()
    return {"removed": str(path), "layer": source}
