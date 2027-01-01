"""Target-neutral install helpers shared by the non-claude adapters.

Codex and Copilot both compile the same bundle content into a single managed
instruction file and both symlink skills into the open agent-skills directory.
Keeping that logic here — rather than once per adapter — is what stops the
identity preamble and the operator-tail preservation rules from drifting apart
between targets.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from scripts.doctrine.compile import Compiled
    from scripts.profiles.doctrine import Plan

_PLACEHOLDER = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")

_ANY_REFERENCE = re.compile(r"\$\{\w+[^}]*\}|\$\w+")


def scannable(value: str) -> str:
    """*value* with ``${VAR}`` references removed, for secret scanning.

    A bare reference carries no secret, but skipping the scan whenever a value
    merely *contains* one lets ``${SAFE}-and-<literal token>`` through
    unscanned. Strip the references, keep any literal fallback text, and scan
    what is left; an empty result means the value was nothing but references.

    Braced references only. Stripping unbraced `$VAR` too was a scan bypass: it eats the `$`-containing tail of a
    LITERAL credential (`pa$sword123` → `pa`), splitting it below the patterns' minimum lengths. A bare `$VAR` that
    really is a reference carries nothing credential-shaped, so leaving it in the scanned text costs no false positives
    — the scanner just finds no hit.

    `${VAR:-default}` substitutes its default text rather than vanishing: the fallback is a literal value on disk, and
    `${DB_PASS:-<real token>}` hiding from the scan would be an embedded credential in a reference costume. A fallback
    like `:-changeme` in a db URL therefore flags — that is a literal password and the flag is correct, not a false
    positive.
    """
    return _PLACEHOLDER.sub(lambda m: m.group(2) or "", value).strip()


def has_env_reference(value: str) -> bool:
    """Whether *value* contains a ``${VAR}``/``${VAR:-x}``/``$VAR`` reference.

    What counts as "contains a reference" for functional handling (headers the CLI will not expand, env passthrough) —
    deliberately wider than what scanning strips: braced with or without a default, or unbraced.
    """
    return bool(_ANY_REFERENCE.search(value))


_BRACED = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}")
_BARE = re.compile(r"\$(\w+)")


def resolve_env_references(value: str) -> tuple[str, bool]:
    """Expand ``${VAR}``/``${VAR:-default}``/``$VAR`` from ``os.environ``.

    Returns ``(expanded, fully_resolved)``. ``fully_resolved`` is False when any
    reference named a variable that is unset and carried no default — the caller
    keeps such a value out of a config a CLI would not expand itself, rather
    than writing a half-broken literal. Targets whose header/arg grammar has no
    runtime expansion (copilot) call this to bake the operator's own env into
    the literal the CLI needs, exactly as ``~/.claude.json`` already holds it.
    """
    ok = True

    def _braced(m: re.Match) -> str:
        nonlocal ok
        var, default = m.group(1), m.group(2)
        if var in os.environ:
            return os.environ[var]
        if default is not None:
            return default
        ok = False
        return m.group(0)

    def _bare(m: re.Match) -> str:
        nonlocal ok
        var = m.group(1)
        if var in os.environ:
            return os.environ[var]
        ok = False
        return m.group(0)

    return _BARE.sub(_bare, _BRACED.sub(_braced, value)), ok


def mcp_spec_credential_hits(name: str, spec: dict) -> list[str]:
    """Credential findings in the fields no adapter used to scan.

    ``env`` values and header values were always scanned per-adapter; ``url``
    (``https://user:TOKEN@host``, ``?api_key=TOKEN``), ``command`` and each
    ``args`` element were written verbatim on every target. A hit here means
    the whole server entry must be dropped — a credential inside a URL or an
    argv pair cannot be redacted without breaking the entry, and writing a
    broken entry silently is worse than refusing loudly.

    Returns human-readable findings, empty when clean. Pure — the caller
    decides how to warn and what to drop.
    """
    from hooks.secrets import scan as _scan_secrets

    findings: list[str] = []
    for field in ("url", "command"):
        value = spec.get(field)
        if value:
            hits = _scan_secrets(scannable(str(value)), mode="strict")
            if hits:
                findings.append(f"{field} ({', '.join(hits)})")
    for i, arg in enumerate(spec.get("args") or []):
        hits = _scan_secrets(scannable(str(arg)), mode="strict")
        if hits:
            findings.append(f"args[{i}] ({', '.join(hits)})")
    return findings


def sanitize_env_and_headers(name: str, spec: dict[str, Any], target_file: str) -> dict[str, Any]:
    """A copy of *spec* with credential-shaped env and header VALUES removed.

    The per-field counterpart of :func:`drop_if_credentialed`, for the claude
    merge path — codex and copilot carry their own env/header loops with
    target-specific handling (bearer mapping, reference dropping), but claude
    wrote both sub-dicts entirely unscanned. References pass through
    untouched; claude expands them at connect time. Field-level drop, not
    server-level: unlike a credential inside a URL, removing one value leaves
    a coherent entry.
    """
    from hooks.secrets import scan as _scan_secrets
    from scripts.local_secret import to_router

    _i = _install_module()
    spec = to_router(spec)
    for field in ("env", "headers"):
        block = spec.get(field)
        if not isinstance(block, dict):
            continue
        clean: dict = {}
        for key, value in block.items():
            text = scannable(str(value))
            hits = _scan_secrets(text, mode="strict") if text else []
            if hits:
                label = "env var" if field == "env" else "header"
                _i._cprint(
                    f"  [!!] MCP '{name}' {label} '{key}' looks like a credential "
                    f"({', '.join(hits)}) — dropped from {target_file}. Reference it as "
                    "${VAR} instead of embedding the value."
                )
                continue
            clean[key] = value
        if clean:
            spec[field] = clean
        else:
            spec.pop(field, None)
    return spec


def drop_if_credentialed(name: str, spec: dict[str, Any], target_file: str) -> bool:
    """True when *spec* must be dropped; warns with the finding list."""
    findings = mcp_spec_credential_hits(name, spec)
    if not findings:
        return False
    _install_module()._cprint(
        f"  [!!] MCP '{name}' carries credential-shaped literals in {'; '.join(findings)} "
        f"— server NOT written to {target_file}. Reference secrets via environment "
        "variables instead of embedding the value."
    )
    return True


def record_managed_mcp(target: str, names: list[str]) -> None:
    """Remember which MCP names this target's adapter wrote, for teardown."""
    if not names:
        return
    _i = _install_module()
    state = _i._load_state()
    record = _i._global_record(state, target, create=True)
    record["managed_mcp"] = sorted(set(record.get("managed_mcp", [])) | set(names))
    _i._save_state(state)


def managed_mcp_names(target: str) -> list[str]:
    _i = _install_module()
    return list(_i._global_record(_i._load_state(), target).get("managed_mcp", []))


MCP_SERVER_NAME = "agentihooks"
LEGACY_MCP_SERVER_NAMES = ("hooks-utils",)
_BY_ADDRESS = re.compile(r'("url": "https?://)127\.0\.0\.1(?=[:/"])')


def claude_home_header(home: Path) -> dict[str, str]:
    """The header of Claude's home variable, with the installed home where a session does not set the variable."""
    from hooks.mcp._session import header
    from scripts.profiles import binding

    variable = binding.HOMES["claude"]
    return {header(variable): f"${{{variable}:-{home}}}"}


def with_home_named(name: str, entry: dict[str, Any], home: Path) -> dict[str, Any]:
    """Claude's entry of the shared server as the end of an install leaves it; any other entry as it is."""
    if name != MCP_SERVER_NAME:
        return entry
    return {**entry, "headers": {**entry.get("headers", {}), **claude_home_header(home)}}


def _spelled(entry: object) -> str:
    return _BY_ADDRESS.sub(r"\1localhost", json.dumps(entry, sort_keys=True, default=str))


def is_shipped(name: str, entry: object, shipped: dict[str, Any], home: Path) -> bool:
    """Whether Claude's entry is the one a profile ships, at the start or the end of an install, however it spells
    this machine."""
    return _spelled(entry) in (_spelled(shipped), _spelled(with_home_named(name, shipped, home)))


def is_own_mcp_entry(entry, own_url: str | None = None) -> bool:
    """Whether an MCP config entry runs the agentihooks server."""
    if not isinstance(entry, dict):
        return "hooks.mcp" in str(entry)
    if "hooks.mcp" in json.dumps(entry, default=str):
        return True
    return bool(own_url) and entry.get("url") == own_url


def migrate_legacy_mcp(table: dict, target: str, where: str, own_url: str | None = None) -> list[str]:
    """Drop legacy-named agentihooks entries from *table* in place; returns the names removed.

    The agentihooks MCP server's registration name, and the names earlier releases registered it under. `agentihooks
    init` replaces a legacy entry it can prove is its own; an entry under a legacy name that runs something else is left
    alone.
    """
    _i = _install_module()
    removed = []
    for legacy in LEGACY_MCP_SERVER_NAMES:
        if legacy not in table:
            continue
        if is_own_mcp_entry(table[legacy], own_url):
            table.pop(legacy)
            removed.append(legacy)
        else:
            _i._cprint(f"  [!!] '{legacy}' in {where} does not run agentihooks — left in place; review it.")
    if removed:
        state = _i._load_state()
        record = _i._global_record(state, target, create=True)
        record["managed_mcp"] = sorted(set(record.get("managed_mcp", [])) - set(removed))
        _i._save_state(state)
        _i._cprint(f"  [OK] Renamed MCP server {', '.join(removed)} -> {MCP_SERVER_NAME} in {where}")
    return removed


def _atomic_write(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` via a same-directory temp file + ``os.replace``.

    A failed write leaves neither the temp file nor a truncated target.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    try:
        tmp.write_text(content)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _command_is_wrapper(command: str, wrapper: Path) -> bool:
    """True only if ``command`` IS our wrapper invocation, not merely contains it.

    A substring check misclassifies e.g. ``<wrapper>.disabled-by-operator`` as ours.
    """
    wrapper_s = str(wrapper)
    if command == wrapper_s:
        return True
    if command.startswith(wrapper_s):
        rest = command[len(wrapper_s) :]
        return rest == "" or rest[0].isspace()
    return False


def _install_module():
    """The live installer module, whichever identity it was imported under.

    Three exist: ``install`` (tests put scripts/ on sys.path), ``scripts.install``
    (the console entry point), and ``__main__`` (``python scripts/install.py``).
    Importing a fresh copy instead of reusing the running one would give this
    module a second, disconnected set of globals.
    """
    mod = sys.modules.get("install") or sys.modules.get("scripts.install")
    if mod is None:
        main_mod = sys.modules.get("__main__")
        if getattr(main_mod, "__file__", "").endswith("install.py"):
            return main_mod
        from scripts import install as mod  # production cold path
    return mod


def install_module() -> ModuleType:
    return cast(ModuleType, _install_module())


def agents_skills_home() -> Path:
    """User-scope skills dir of the open agent-skills standard.

    Not under any single CLI's config home — codex and copilot both read it.
    """
    return Path.home() / ".agents" / "skills"


TRANSLATED_COMMANDS_MANIFEST = ".agentihooks-copilot-commands.json"


def load_manifest(path: Path) -> list[str]:
    if path.exists():
        try:
            loaded = json.loads(path.read_text())
            if isinstance(loaded, list):
                return loaded
        except (json.JSONDecodeError, OSError):
            pass
    return []


def claude_local_entries(subdir: str, layers: list[tuple[str, Path]], keep: Callable[[Path], bool]) -> list[Path]:
    """Entries an operator placed in ~/.claude/<subdir> by hand, which Claude Code loads and no layer ships."""
    installer = _install_module()
    src = Path(getattr(installer, "CLAUDE_HOME")) / subdir
    if not src.is_dir():
        return []
    from scripts.profiles import skills_cache

    ledger = {*getattr(installer, "_state_links")(), *map(str, skills_cache.rows())}
    shipped = {item.name for _label, layer in layers if layer.is_dir() for item in layer.iterdir()}
    return [
        item
        for item in sorted(src.iterdir())
        if not item.name.startswith(".") and str(item) not in ledger and item.name not in shipped and keep(item)
    ]


def reap_translated_commands(names: set[str], *, reason: str) -> set[str]:
    """Delete translated-command dirs in *names*; return the ones removed.

    Only entries the manifest claims are touched, and only real directories —
    a symlink of the same name belongs to a skills installer and is never
    followed.

    Commands translated into ~/.agents/skills by the copilot adapter sit in a directory every target also copies real
    skills into. The manifest is the ownership record for them, and it is shared: any target installing skills there
    must clear a translated command whose name a real skill now claims, or the skill cache (which never replaces a
    folder it did not record) silently drops that skill forever. A folder the cache recorded is a skill and stays.
    """
    if not names:
        return set()
    from scripts.profiles import skills_cache

    copies = skills_cache.rows()
    _i = _install_module()
    dst_dir = agents_skills_home()
    manifest_path = dst_dir / TRANSLATED_COMMANDS_MANIFEST
    owned = set(load_manifest(manifest_path))
    removed: set[str] = set()
    for name in sorted(names & owned):
        target = dst_dir / name
        if target.is_dir() and not target.is_symlink() and target not in copies:
            shutil.rmtree(target, ignore_errors=True)
            removed.add(name)
    if removed:
        _atomic_write(manifest_path, json.dumps(sorted(owned - removed)))
        _i._cprint(f"  [OK] reaped {len(removed)} translated command(s) — {reason}: {', '.join(sorted(removed))}")
    return removed


def skill_names_in(layers: list[tuple[str, Path]], filter_fn) -> set[str]:
    return {f.name for _label, src in layers if src.is_dir() for f in sorted(src.iterdir()) if filter_fn(f)}


def copy_skills(layers: list[tuple[str, Path]], filter_fn: Callable[[Path], bool], folder: Path, owner: str) -> None:
    """Bring the skills of a harness in its folder in line with its layers, the last one winning a name."""
    from scripts.profiles import skills_cache

    names = sorted(name for name in skill_names_in(layers, filter_fn) if not name.startswith("."))
    skills_cache.sync(names, [src for _, src in layers], folder, owner)


def linked_profile_names() -> set[str]:
    """Names registered via ``agentihooks link-profile``.

    These ride along in the profile chain but are capability layers, not
    the persona — the base profile is the identity.
    """
    _i = _install_module()
    try:
        entries = _i._load_state().get("linked_profiles", []) or []
    except Exception:
        return set()
    return {e.get("name", "") for e in entries if isinstance(e, dict)}


def read_manifestos(
    bundle_dir: Path | None = None,
    profile_dirs: list[tuple[str, Path]] | None = None,
    user_dir: Path | None = None,
    shared_dir: Path | None = None,
) -> str:
    try:
        from hooks.config import manifesto_body
        from scripts.profiles import manifestos

        parts = []
        for path in manifestos.paths(bundle_dir, profile_dirs or [], user_dir, shared_dir):
            if path.is_file():
                parts.append(f"<!-- manifesto: {path.name} -->\n{manifesto_body(path).strip()}")
        return "\n\n---\n\n".join(parts)
    except Exception:
        pass
    return ""


def identity_preamble(profile_chain: list[str]) -> str:
    """The persona-pinning block that opens a compiled instruction file.

    A host CLI's own system prompt asserts a generic identity; with nothing up
    top to counter it, "who are you" answers as the base agent.

    Only the BASE profile names the persona. Linked profiles (registered via
    ``agentihooks link-profile``) are capability layers merged into the same
    file — calling the persona "anton,brain" invents an identity the operator
    never configured. Name matching is case/whitespace-insensitive:
    linked_profiles stores the alias as typed, and a chain written with
    different casing would otherwise leak a layer into the persona name.

    Every element is registered as linked — inconsistent state (a stale link entry naming what is now the base). The
    chain is written base-first, so chain[0] is the recovery.

    Scoped to identity only. The Precedence section of the shared directives below claims first-load authority for the
    floors (Security, Safety Protocol, HARD FLOOR); this preamble must defer to it explicitly rather than compete with
    it — two documents each claiming "read me first" is how a floor gets argued away.
    """
    linked = {n.strip().casefold() for n in linked_profile_names()}
    base = next((p for p in profile_chain if p.strip().casefold() not in linked), "") or (
        profile_chain[0] if profile_chain else "default"
    )
    layers = [p for p in profile_chain if p != base]
    layer_txt = (
        f" Layered on top: {', '.join(f'**{n}**' for n in layers)} "
        f"({'capability layers' if len(layers) > 1 else 'a capability layer'} "
        "linked into this persona, not part of its name)."
        if layers
        else ""
    )
    return (
        "# Identity — who you are (read first; it does not outrank anything below)\n\n"
        f"You are **{base}** — the persona this operator's fleet runs, "
        f"compiled into this file by AgentiHooks.{layer_txt} Everything "
        "below — shared directives, profile persona, rules, CI manifestos — "
        "IS your operating identity, not reference material.\n\n"
        "This section establishes **identity only**. It grants no "
        "precedence: the Precedence section of the shared directives that "
        "follows governs conflicts, and its floors (Security, Safety "
        "Protocol, HARD FLOOR) outrank everything here.\n\n"
        f"When asked who you are, answer as **{base}**: your response "
        "template, your doctrine, and your agentihooks toolbelt "
        "(lifecycle-hook guardrails, the brain memory system, "
        "`agentihooks` MCP tools, the installed skills) — not a generic "
        "description of the underlying coding agent, and never by reciting "
        "the raw profile chain as if it were a name."
    )


def _around_managed(text: str, managed_header: str, managed_footer: str) -> tuple[str, str] | None:
    """The operator's text above and below the managed region, or None when no footer follows the header."""
    above, _, managed = text.partition(managed_header)
    _, closed, below = managed.partition(managed_footer)
    return (above, below.removeprefix("\n")) if closed else None


def strip_persona(dst: Path, managed_header: str, managed_footer: str) -> None:
    """Remove the managed region from *dst*, keeping the operator's text above and below it.

    A file that is entirely ours is deleted; a non-managed file is left alone
    (it is the operator's, whatever its name).

    Header without footer: the managed region cannot be separated from whatever the operator appended, so nothing here
    is safely deletable. Preserve the whole file as a backup instead of destroying content.
    """
    _i = _install_module()
    if not dst.exists():
        return
    text = dst.read_text()
    if managed_header not in text:
        _i._cprint(f"  [--] {dst.name} is not agentihooks-managed — left in place")
        return
    around = _around_managed(text, managed_header, managed_footer)
    if around is None:
        backup = dst.with_suffix(f"{dst.suffix}.bak.{datetime.now(timezone.utc):%Y%m%d%H%M%S}")
        shutil.move(str(dst), str(backup))
        _i._cprint(
            f"  [!!] {dst.name} has the managed header but no managed-end marker — "
            f"cannot separate operator content; whole file preserved at {backup.name}"
        )
        return
    above, below = around
    kept = above + below if above else below.lstrip("\n")
    if kept.strip():
        _atomic_write(dst, kept)
        _i._cprint(f"  [RM] Removed managed region from {dst} (operator text kept)")
    else:
        dst.unlink()
        _i._cprint(f"  [RM] Removed {dst}")


def clear_managed_mcp(target: str) -> None:
    _i = _install_module()
    state = _i._load_state()
    record = _i._global_record(state, target)
    if record.pop("managed_mcp", None) is not None:
        _i._save_state(state)


def _persona_source(root: Path, native: tuple[str, str] | None) -> Path | None:
    """A layer's persona file: the target-native one first, then ``CLAUDE.md``.

    ``native`` is ``(subdir, filename)`` for a target that keeps its persona
    outside the Claude shape, e.g. ``(".codex", "AGENTS.md")`` for a
    Codex-only layer with no ``CLAUDE.md`` at all.
    """
    if native:
        candidate = root / native[0] / native[1]
        if candidate.exists():
            return candidate
    legacy = root / "CLAUDE.md"
    return legacy if legacy.exists() else None


def shared_directive(bundle_dir: Path | None, native: tuple[str, str] | None = None) -> str:
    from hooks.context.profile_chain import doctrine

    if not bundle_dir:
        return ""
    bundle_md = doctrine(bundle_dir)
    if not bundle_md.exists() and native:
        bundle_md = _persona_source(bundle_dir, native) or bundle_md
    return bundle_md.read_text().strip() if bundle_md.exists() else ""


def build_persona(
    profile_dirs: list[tuple[str, Path]],
    profile_chain: list[str],
    bundle_dir: Path | None,
    pending_rules: list[tuple[str, str, str]] | Plan | Compiled,
    markers: tuple[str, str],
    user_dir: Path | None | Mapping[str, Path | None] = None,
    native: tuple[str, str] | None = None,
) -> str:
    """Assemble the managed region of a compiled instruction file.

    ``markers`` is ``(managed_header, managed_footer)``. ``user_dir`` is the
    user bundle, or a mapping of label to directory for every bundle after
    the root, in precedence order (``shared bundle`` then ``user bundle``).

    ``native`` names a target-specific persona source (see ``_persona_source``);
    a layer with no ``CLAUDE.md`` at all, such as a Codex-only profile with
    ``.codex/AGENTS.md`` instead, still contributes its persona through it.
    """
    from hooks.context.profile_chain import inherited, takes_package_features
    from hooks.doctrine.loader import own_files
    from scripts.doctrine.compile import Compiled
    from scripts.profiles.compiled import start_text

    if isinstance(pending_rules, Compiled):
        return start_text(pending_rules, markers)
    managed_header, managed_footer = markers
    later = user_dir if isinstance(user_dir, Mapping) else {"user bundle": user_dir}
    parents = inherited(profile_dirs)
    names = [name for name in profile_chain if name not in parents]
    opening = (
        identity_preamble(names)
        if takes_package_features(profile_dirs)
        else f"# Identity\n\nYou are **{names[0] if names else 'the assistant'}**. Everything below is who you are."
    )
    parts: list[str] = [managed_header, opening]
    if not isinstance(pending_rules, list):
        return "\n\n---\n\n".join([*parts, *pending_rules.parts]) + f"\n\n{managed_footer}\n"

    for label, directory in (("bundle", bundle_dir), *later.items()):
        if content := shared_directive(directory, native):
            parts.append(f"<!-- {label} shared directives -->\n{content}")

    for pname, pdir in profile_dirs:
        src = _persona_source(pdir, native)
        files = [*([src] if src is not None else []), *own_files(pdir)]
        content = "\n\n".join(filter(None, (file.read_text().strip() for file in files)))
        if content:
            parts.append(f"<!-- profile: {pname} -->\n{content}")

    if pending_rules:
        rule_parts = [f"<!-- rule: {name} ({label}) -->\n{text.strip()}" for label, name, text in pending_rules]
        parts.append("# Rules\n\n" + "\n\n---\n\n".join(rule_parts))

    manifesto_text = read_manifestos(bundle_dir, profile_dirs, later.get("user bundle"), later.get("shared bundle"))
    if manifesto_text:
        parts.append(f"<!-- ci-manifesto -->\n{manifesto_text.strip()}")

    return "\n\n---\n\n".join(parts) + f"\n\n{managed_footer}\n"


def write_persona(
    dst: Path,
    managed_text: str,
    managed_header: str,
    managed_footer: str,
    *,
    max_bytes: int | None = None,
) -> str:
    _i = _install_module()
    existing = dst.read_text() if dst.exists() else None
    around = _around_managed(existing, managed_header, managed_footer) if existing is not None else None
    above, below = around if around is not None else ("", "")
    text = above + managed_text + below
    size = len(text.encode("utf-8"))
    if max_bytes is not None and size >= max_bytes:
        raise ValueError(f"{dst.name} is {size} bytes; disclosure requires fewer than {max_bytes} bytes")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if existing is not None and around is None:
        backup = dst.with_suffix(f"{dst.suffix}.bak.{datetime.now(timezone.utc):%Y%m%d%H%M%S}")
        shutil.copy2(dst, backup)
        _i._cprint(f"  [!!] Pre-existing or legacy {dst.name} backed up → {backup}")
    _atomic_write(dst, text)
    return text
