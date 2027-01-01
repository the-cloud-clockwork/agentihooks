import sys
from collections.abc import Callable
from pathlib import Path

from hooks.context.profile_chain import layer_root, unlayered
from scripts import codex_status_line, compaction_limit
from scripts.targets._common import _install_module


def native_settings(
    install_target: str,
    profile_dirs: list[tuple[str, Path]],
    settings_profile: tuple[str, Path] | None,
    say: Callable[[str], None] | None = None,
) -> dict:
    _i = _install_module()
    say = say or _i._cprint
    raw_settings = _i._load_native_layer(_i.PROFILES_DIR / "_base" / _i._NATIVE_BASE_NAME[install_target])
    rendered: dict = _i.substitute_paths(raw_settings)
    base = rendered = _i.substitute_paths(rendered, "__PYTHON__", str(_i._detect_venv() or sys.executable))

    # --- 1a. Bundle-global native overrides: root, shared, then user ---
    # Settings gain the bundle rung that MCP already had; without it a bundle
    # can only express fleet-wide settings by repeating them in every profile.
    bundles = _i._bundle_roots()
    for kind, bundle_root in bundles:
        label = f"Applied {_i._BUNDLE_LABELS[kind]} overrides: {{path}}"
        rendered = _apply_layer(rendered, install_target, layer_root(bundle_root), label, say)

    # --- 1b. Apply per-profile overrides (chained: each profile merges on top) ---
    for _, pdir in unlayered(profile_dirs, (root for _, root in bundles)):
        rendered = _apply_layer(rendered, install_target, pdir, "Applied profile overrides: {path}", say)

    # --- 1b2. Apply settings-profile overlay (settings.json + MCP only, not rules/CLAUDE.md) ---
    settings_profile_dir = settings_profile[1] if settings_profile else None
    if settings_profile:
        name = settings_profile[0]
        label = f"Applied settings-profile overlay: {name} ({_i._profile_source_label(name)})"
        rendered = _apply_layer(rendered, install_target, settings_profile_dir, label, say)

    from scripts.profile_telemetry import apply_collector_env, apply_langfuse_env

    apply_langfuse_env(rendered, profile_dirs, settings_profile_dir)
    apply_collector_env(rendered)
    return compaction_limit.apply(codex_status_line.apply(rendered, base, install_target), install_target)


def _apply_layer(rendered: dict, install_target: str, root: Path, label: str, say) -> dict:
    _i = _install_module()
    path = _i._native_layer_path(root, install_target, _i._NATIVE_SETTINGS_NAME)
    if not path:
        return rendered
    layer = _i._load_native_layer(path)
    # Resolve relative paths in hook commands against the layer's root
    # (claude only — codex/copilot hooks are adapter-written, never
    # declared in their native settings files).
    if install_target == "claude":
        layer = _i._resolve_profile_hook_paths(layer, root)
    say(label.replace("{path}", str(path)))
    return _i._deep_merge(rendered, layer)
