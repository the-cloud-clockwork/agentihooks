import json
from pathlib import Path
from typing import Any

import pytest

from hooks import config
from hooks.context import profile_chain
from scripts.profiles import manifestos, sources
from scripts.targets._common import build_persona, read_manifestos
from tests.test_profile_render import world as world

SHIPPED = Path(__file__).resolve().parents[1] / "profiles" / "package" / "manifestos"
PACKAGE = [
    "CI-MANIFESTO.md",
    "DELIVERY-REQUIREMENTS-MANIFESTO.md",
    "DEVELOPMENT-MANIFESTO.md",
    "FASTMCP-MANIFESTO.md",
]
ENGINEER = ["CI-MANIFESTO.md", "DEVELOPMENT-MANIFESTO.md", "FASTMCP-MANIFESTO.md"]


def _bundle(tmp_path: Path) -> Path:
    root = tmp_path / "bundle"
    manifests = root / "manifestos"
    manifests.mkdir(parents=True)
    (manifests / "README.md").write_text("directory docs")
    (manifests / "uno.md").write_text("# Uno")
    (manifests / "dos.md").write_text("# Dos")
    return root


def test_bundle_loads_every_manifesto_in_filename_order(monkeypatch, tmp_path):
    root = _bundle(tmp_path)
    monkeypatch.delenv("CI_MANIFESTO_PATH", raising=False)
    monkeypatch.delenv("MANIFESTOS_DIR", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SKIP_MANIFESTO", raising=False)

    paths = config._resolve_manifesto_paths(root)

    assert [Path(path).name for path in paths] == ["dos.md", "uno.md"]
    content = read_manifestos(root)
    assert "# Dos" in content
    assert "# Uno" in content
    assert "directory docs" not in content


def test_skip_manifesto_is_comma_separated_and_extension_optional(monkeypatch, tmp_path):
    root = _bundle(tmp_path)
    monkeypatch.delenv("CI_MANIFESTO_PATH", raising=False)
    monkeypatch.delenv("MANIFESTOS_DIR", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_SKIP_MANIFESTO", "UNO.md, tres")

    paths = config._resolve_manifesto_paths(root)

    assert [Path(path).name for path in paths] == ["dos.md"]


def test_explicit_manifesto_path_remains_single_file_override(monkeypatch, tmp_path):
    root = _bundle(tmp_path)
    explicit = tmp_path / "explicit.md"
    explicit.write_text("# Explicit")
    monkeypatch.setenv("CI_MANIFESTO_PATH", str(explicit))

    assert config._resolve_manifesto_paths(root) == [str(explicit)]


def _scoped(tmp_path: Path) -> Path:
    root = tmp_path / "scoped"
    manifests = root / "manifestos"
    manifests.mkdir(parents=True)
    (manifests / "README.md").write_text("directory docs")
    (manifests / "dev.md").write_text("---\nroles: [engineer, planner]\n---\n# Dev\ndev body\n")
    (manifests / "guard.md").write_text("---\nroles: [cicd]\n---\n\n# Guard\nguard body\n")
    (manifests / "core.md").write_text("# Core\ncore body\n")
    (manifests / "solo.md").write_text("---\nroles: Master\n---\n# Solo\n")
    return root


def _names(paths) -> list[str]:
    return [Path(path).name for path in paths]


def _clean_env(monkeypatch):
    for key in ("CI_MANIFESTO_PATH", "MANIFESTOS_DIR", "AGENTIHOOKS_SKIP_MANIFESTO"):
        monkeypatch.delenv(key, raising=False)


def _profile(tmp_path: Path, name: str, yml: str = "", env: dict | None = None) -> tuple[str, Path]:
    path = tmp_path / "profiles" / name
    (path / ".claude").mkdir(parents=True)
    if yml:
        (path / "profile.yml").write_text(yml)
    if env is not None:
        (path / ".claude" / "settings.overrides.json").write_text(json.dumps({"env": env}))
    return name, path


def _role(name: str) -> tuple[str, Path]:
    return f"package:{name}", profile_chain.PACKAGE_ROLES / name


def test_roles_front_matter_filters_by_role_and_absent_roles_reach_every_role(monkeypatch, tmp_path):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)

    assert _names(config._resolve_manifesto_paths(root, role="engineer")) == ["core.md", "dev.md"]
    assert _names(config._resolve_manifesto_paths(root, role="cicd")) == ["core.md", "guard.md"]
    assert _names(config._resolve_manifesto_paths(root, role="master")) == ["core.md", "solo.md"]
    assert _names(config._resolve_manifesto_paths(root, role="QA")) == ["core.md"]
    assert _names(config._resolve_manifesto_paths(root)) == ["core.md", "dev.md", "guard.md", "solo.md"]


def test_choice_includes_and_excludes_by_name_over_the_role(monkeypatch, tmp_path):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)

    paths = config._resolve_manifesto_paths(root, role="engineer", choice={"guard": True, "core": False})

    assert _names(paths) == ["dev.md", "guard.md"]


def test_skip_manifesto_still_wins_over_an_include(monkeypatch, tmp_path):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    monkeypatch.setenv("AGENTIHOOKS_SKIP_MANIFESTO", "guard")

    assert _names(config._resolve_manifesto_paths(root, role="cicd", choice={"guard": True})) == ["core.md"]


def test_manifesto_roles_and_body_read_the_front_matter(tmp_path):
    root = _scoped(tmp_path)
    manifests = root / "manifestos"
    (manifests / "broken.md").write_text("---\nroles: [a\n---\n# Broken\n")
    (manifests / "unclosed.md").write_text("---\nroles: [cicd]\n# Unclosed\n")
    (manifests / "listed.md").write_text("---\n- roles\n---\n# Listed\n")
    (manifests / "crlf.md").write_bytes(b"--- \r\nroles: [qa]\r\n---\t\r\n\r\n# Crlf\r\n")
    (manifests / "padded.md").write_text("---\nroles: [qa]\n---\n\n  indented body\n")

    assert config.manifesto_roles(manifests / "dev.md") == ["engineer", "planner"]
    assert config.manifesto_roles(manifests / "solo.md") == ["master"]
    assert config.manifesto_roles(manifests / "core.md") is None
    assert config.manifesto_roles(manifests / "broken.md") is None
    assert config.manifesto_roles(manifests / "unclosed.md") is None
    assert config.manifesto_roles(manifests / "listed.md") is None
    assert config.manifesto_body(manifests / "dev.md") == "# Dev\ndev body\n"
    assert config.manifesto_body(manifests / "guard.md") == "# Guard\nguard body\n"
    assert config.manifesto_body(manifests / "core.md") == "# Core\ncore body\n"
    assert config.manifesto_body(manifests / "broken.md") == "---\nroles: [a\n---\n# Broken\n"
    assert config.manifesto_body(manifests / "listed.md") == "---\n- roles\n---\n# Listed\n"
    assert config.manifesto_roles(manifests / "crlf.md") == ["qa"]
    assert config.manifesto_body(manifests / "crlf.md") == "# Crlf\n"
    assert config.manifesto_body(manifests / "padded.md") == "  indented body\n"
    assert config.manifesto_name(" Dev.MD ") == "dev"


def test_chain_paths_take_the_package_role_and_profile_choices_in_chain_order(monkeypatch, tmp_path):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    base = _profile(tmp_path, "base", "manifestos:\n  include: [Guard.md]\n  exclude: [solo]\n")
    top = _profile(tmp_path, "top", "manifestos:\n  exclude: [guard]\n  include: [solo, core]\n")

    assert _names(manifestos.paths(root, [_role("engineer")])) == ["core.md", "dev.md"]
    assert _names(manifestos.paths(root, [_role("cicd")])) == ["core.md", "guard.md"]
    assert _names(manifestos.paths(root, [base, _role("engineer")])) == ["core.md", "dev.md", "guard.md"]
    assert _names(manifestos.paths(root, [base, top, _role("engineer")])) == ["core.md", "dev.md", "solo.md"]
    assert _names(manifestos.paths(root, [base])) == ["core.md", "dev.md", "guard.md"]
    assert manifestos.choice([base, top]) == {"guard": False, "solo": True, "core": True}
    scalar = _profile(tmp_path, "scalar", "manifestos:\n  include: GUARD.md\n  exclude: dev\n")
    assert manifestos.choice([scalar]) == {"guard": True, "dev": False}
    assert manifestos.choice([_profile(tmp_path, "bare", "manifestos: [guard]\n")]) == {}


def test_chain_paths_honour_the_enabled_setting_from_the_chain(monkeypatch, tmp_path):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    monkeypatch.setenv("CI_MANIFESTO_ENABLED", "false")
    off = _profile(tmp_path, "off", env={"CI_MANIFESTO_ENABLED": "false"})
    on = _profile(tmp_path, "on", env={"CI_MANIFESTO_ENABLED": "Yes"})
    silent = _profile(tmp_path, "silent", env={"OTHER": "1"})

    assert _names(manifestos.paths(root, [_role("cicd")])) == ["core.md", "guard.md"]
    assert manifestos.paths(root, [off, _role("cicd")]) == []
    assert manifestos.paths(root, [off, silent]) == []
    assert _names(manifestos.paths(root, [off, on])) == ["core.md", "dev.md", "guard.md", "solo.md"]
    assert manifestos.enabled(root, [on, off]) is False
    assert manifestos.enabled(None, []) is True
    assert manifestos.enabled(None, [off, _profile(tmp_path, "one", env={"CI_MANIFESTO_ENABLED": "1"})]) is True
    assert manifestos.enabled(None, [_profile(tmp_path, "typo", env={"CI_MANIFESTO_ENABLED": "on"})]) is False


def test_bundle_settings_layer_can_disable_manifestos(monkeypatch, tmp_path):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.overrides.json").write_text(json.dumps({"env": {"CI_MANIFESTO_ENABLED": "0"}}))

    assert manifestos.paths(root, []) == []


def test_persona_holds_only_the_role_manifestos_without_front_matter(monkeypatch, tmp_path):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    off = _profile(tmp_path, "off", env={"CI_MANIFESTO_ENABLED": "false"})

    markers = ("<!-- head -->", "<!-- foot -->")
    engineer = build_persona([_role("engineer")], ["package:engineer"], root, [], markers)
    cicd = build_persona([_role("cicd")], ["package:cicd"], root, [], markers)
    silent = build_persona([off, _role("cicd")], ["off"], root, [], markers)

    assert engineer.endswith(
        "<!-- ci-manifesto -->\n<!-- manifesto: core.md -->\n# Core\ncore body\n\n---\n\n"
        "<!-- manifesto: dev.md -->\n# Dev\ndev body\n\n<!-- foot -->\n"
    )
    assert cicd.endswith(
        "<!-- ci-manifesto -->\n<!-- manifesto: core.md -->\n# Core\ncore body\n\n---\n\n"
        "<!-- manifesto: guard.md -->\n# Guard\nguard body\n\n<!-- foot -->\n"
    )
    assert "<!-- ci-manifesto -->" not in silent and "<!-- manifesto:" not in silent


def test_doctrine_sources_list_only_the_role_manifestos(monkeypatch, tmp_path):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)

    files = sources.doctrine_files(root, [_role("cicd")])

    assert [file.name for file in files if file.parent.name == "manifestos"] == ["core.md", "guard.md"]


def test_global_install_appends_only_the_chain_manifestos(monkeypatch, tmp_path):
    from scripts import install

    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    home = tmp_path / "claude"
    home.mkdir()
    (home / "CLAUDE.md").write_text("# Persona\n")
    monkeypatch.setattr(install, "CLAUDE_HOME", home)
    monkeypatch.setattr(config, "CI_MANIFESTO_ENABLED", True)

    install._append_ci_manifesto_to_claude_md(root, [_role("cicd")])

    text = (home / "CLAUDE.md").read_text()
    assert (
        "<!-- manifesto: core.md -->\n# Core\ncore body\n\n---\n\n<!-- manifesto: guard.md -->\n# Guard\nguard body"
        in text
    )
    assert "dev.md" not in text and "solo.md" not in text and "roles:" not in text


def test_list_prints_the_role_by_manifesto_matrix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    roles = tmp_path / "roles"
    for name in ("qa", "planner", "Master", "engineer", "cicd", "_guards"):
        (roles / name).mkdir(parents=True)
    (roles / "notes.md").write_text("not a role")
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", roles)

    assert manifestos.main(["list", "--bundle", str(root)]) == 0

    assert capsys.readouterr().out == (
        "manifesto  layer   Master  cicd  engineer  planner  qa\n"
        "core.md    bundle  x       x     x         x        x\n"
        "dev.md     bundle  -       -     x         x        -\n"
        "guard.md   bundle  -       x     -         -        -\n"
        "solo.md    bundle  x       -     -         -        -\n"
    )


def test_list_names_an_empty_manifesto_folder(monkeypatch, tmp_path, capsys):
    _clean_env(monkeypatch)
    (tmp_path / "empty" / "manifestos").mkdir(parents=True)

    assert manifestos.main(["list", "--bundle", str(tmp_path / "empty")]) == 1

    assert capsys.readouterr().err == f"No manifestos in {tmp_path / 'empty' / 'manifestos'}\n"


def test_skip_manifesto_splits_on_commas_without_spaces(monkeypatch, tmp_path):
    root = _bundle(tmp_path)
    _clean_env(monkeypatch)
    monkeypatch.setenv("AGENTIHOOKS_SKIP_MANIFESTO", "uno,dos")

    assert config._resolve_manifesto_paths(root) == []


def test_body_keeps_a_leading_x_after_the_front_matter(tmp_path):
    path = tmp_path / "xray.md"
    path.write_text("---\nroles: [qa]\n---\n\nXray body\n")

    assert config.manifesto_body(path) == "Xray body\n"


def test_manifestos_read_as_utf8_under_a_latin1_locale(monkeypatch, tmp_path):
    import io

    default = io.text_encoding
    monkeypatch.setattr(
        io, "text_encoding", lambda encoding, *args: "latin-1" if encoding is None else default(encoding)
    )
    path = tmp_path / "accents.md"
    path.write_bytes("---\nroles: [équipe]\n---\ncafé\n".encode())

    assert config.manifesto_roles(path) == ["équipe"]
    assert config.manifesto_body(path) == "café\n"


def test_matrix_pads_the_header_to_the_longest_manifesto_name(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    roles = tmp_path / "roles"
    (roles / "qa").mkdir(parents=True)
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", roles)
    path = tmp_path / "a-long-manifesto-name.md"
    path.write_text("# Long\n")

    assert (
        manifestos.matrix([path], {}) == "manifesto                 layer   qa\na-long-manifesto-name.md  bundle  x\n"
    )


def test_list_requires_a_command(capsys):
    with pytest.raises(SystemExit) as exit_info:
        manifestos.main([])

    assert exit_info.value.code == 2
    assert capsys.readouterr().err == (
        "usage: agentihooks manifestos [-h] {list} ...\n"
        "agentihooks manifestos: error: the following arguments are required: command\n"
    )


def test_list_help_names_the_command_and_the_bundle_option(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        manifestos.main(["--help"])
    top = capsys.readouterr().out.splitlines()
    with pytest.raises(SystemExit):
        manifestos.main(["list", "--help"])
    listing = capsys.readouterr().out.splitlines()

    assert top[0] == "usage: agentihooks manifestos [-h] {list} ..."
    assert "    list      Print the layer and the package roles of each manifesto" in top
    assert "  --bundle BUNDLE  Bundle to read (default: the linked bundle)" in listing


def test_list_reads_the_linked_bundle_without_a_bundle_option(monkeypatch, tmp_path, capsys):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(root)}})

    assert manifestos.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines()[1].startswith("core.md ")


def test_list_names_the_default_folder_when_no_bundle_is_linked(monkeypatch, tmp_path, capsys):
    _clean_env(monkeypatch)
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_ROOT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {})

    assert manifestos.main(["list"]) == 1
    assert capsys.readouterr().err == "No manifestos in the default manifesto folder\n"


def test_an_empty_bundle_option_reads_the_current_folder(monkeypatch, tmp_path, capsys):
    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_ROOT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    monkeypatch.chdir(root)

    assert manifestos.main(["list", "--bundle", ""]) == 0
    assert capsys.readouterr().out.splitlines()[1].startswith("core.md ")


def test_install_entry_runs_the_manifestos_list_command(monkeypatch, tmp_path, capsys):
    from scripts import install

    root = _scoped(tmp_path)
    _clean_env(monkeypatch)
    monkeypatch.setattr("sys.argv", ["agentihooks", "manifestos", "list", "--bundle", str(root)])

    with pytest.raises(SystemExit) as exit_info:
        install.main()

    assert exit_info.value.code == 0
    assert capsys.readouterr().out.splitlines()[1].startswith("core.md ")


def test_claude_persona_appends_manifestos_for_the_bundle_and_chain(monkeypatch, tmp_path):
    from scripts import install

    bundle = tmp_path / "bundle"
    dirs = [_role("cicd")]
    calls = []
    monkeypatch.setattr(install, "CLAUDE_HOME", tmp_path / "claude")
    monkeypatch.setattr(install, "_cleanup_stale_claude_md_symlink", lambda: None)
    monkeypatch.setattr(install, "_install_system_prompt", lambda *args: None)
    monkeypatch.setattr(install, "_prepend_bundle_claude_md", lambda *args: None)
    monkeypatch.setattr(install, "_append_ci_manifesto_to_claude_md", lambda *args: calls.append(args))

    install._install_claude_persona(dirs, ["package:cicd"], bundle)

    assert calls == [(bundle, dirs, None, None)]


def _package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *names: str) -> Path:
    folder = tmp_path / "package-manifestos"
    folder.mkdir()
    for name in names:
        (folder / name).write_text(f"# Package {name}\n")
    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", folder)
    return folder


def test_the_shipped_package_layer_resolves_with_no_bundle_by_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clean_env(monkeypatch)
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_ROOT", raising=False)
    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", SHIPPED)

    assert _names(config._resolve_manifesto_paths()) == PACKAGE
    assert _names(config._resolve_manifesto_paths(role="master")) == PACKAGE
    assert _names(config._resolve_manifesto_paths(role="engineer")) == ENGINEER
    assert _names(config._resolve_manifesto_paths(role="cicd")) == [*PACKAGE[:2], "FASTMCP-MANIFESTO.md"]
    assert _names(manifestos.paths(None, [_role("qa")])) == ENGINEER


def test_a_bundle_stem_replaces_the_package_manifesto_and_another_stem_adds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clean_env(monkeypatch)
    folder = _package(tmp_path, monkeypatch, "CI-MANIFESTO.md", "DEVELOPMENT-MANIFESTO.md")
    root = tmp_path / "bundle"
    (root / "manifestos").mkdir(parents=True)
    (root / "manifestos" / "development-manifesto.md").write_text("# Bundle development\n")
    (root / "manifestos" / "OWN.md").write_text("# Own\n")

    paths = config._resolve_manifesto_paths(root)

    assert paths == [
        str(folder / "CI-MANIFESTO.md"),
        str(root / "manifestos" / "development-manifesto.md"),
        str(root / "manifestos" / "OWN.md"),
    ]


def test_the_skip_setting_and_a_profile_exclude_drop_a_package_manifesto(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clean_env(monkeypatch)
    _package(tmp_path, monkeypatch, "CI-MANIFESTO.md", "DELIVERY-REQUIREMENTS-MANIFESTO.md")
    monkeypatch.setenv("AGENTIHOOKS_SKIP_MANIFESTO", "ci-manifesto")
    drop = _profile(tmp_path, "drop", "manifestos:\n  exclude: [DELIVERY-REQUIREMENTS-MANIFESTO]\n")

    assert _names(config._resolve_manifesto_paths()) == ["DELIVERY-REQUIREMENTS-MANIFESTO.md"]
    assert manifestos.paths(None, [drop]) == []


def test_the_manifesto_folder_and_path_settings_replace_only_the_bundle_layers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clean_env(monkeypatch)
    folder = _package(tmp_path, monkeypatch, "CI-MANIFESTO.md")
    root = _bundle(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "solo.md").write_text("# Solo\n")
    monkeypatch.setenv("MANIFESTOS_DIR", str(other))

    assert config._resolve_manifesto_paths(root) == [str(folder / "CI-MANIFESTO.md"), str(other / "solo.md")]

    explicit = tmp_path / "ci-manifesto.md"
    explicit.write_text("# Explicit\n")
    monkeypatch.setenv("CI_MANIFESTO_PATH", str(explicit))

    assert config._resolve_manifesto_paths(root) == [str(explicit)]


def test_the_home_fallbacks_still_load_after_the_package_layer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clean_env(monkeypatch)
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_ROOT", raising=False)
    folder = _package(tmp_path, monkeypatch, "CI-MANIFESTO.md")
    legacy = Path.home() / "dev" / "tcc-ecosystem" / "documents" / "anton" / "ANTON-CORE-CI-MANIFESTO.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("# Legacy\n")

    assert config._resolve_manifesto_paths() == [str(legacy), str(folder / "CI-MANIFESTO.md")]

    old = Path.home() / "dev" / "tcc-ecosystem" / "agentihooks-bundle" / "manifestos"
    old.mkdir(parents=True)
    (old / "old.md").write_text("# Old\n")

    assert config._resolve_manifesto_paths() == [str(folder / "CI-MANIFESTO.md"), str(old / "old.md")]


def test_list_prints_the_layer_of_each_manifesto(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _clean_env(monkeypatch)
    _package(tmp_path, monkeypatch, "pkg.md")
    root = tmp_path / "bundle"
    (root / "manifestos").mkdir(parents=True)
    (root / "manifestos" / "core.md").write_text("# Core\n")
    roles = tmp_path / "roles"
    (roles / "qa").mkdir(parents=True)
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", roles)

    assert manifestos.main(["list", "--bundle", str(root)]) == 0

    assert capsys.readouterr().out == ("manifesto  layer    qa\ncore.md    bundle   x\npkg.md     package  x\n")


@pytest.mark.feature("package-manifestos-built-in")
def test_the_doctrine_index_labels_package_manifesto_sections_with_their_layer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.profiles import doctrine

    folder = _package(tmp_path, monkeypatch, "CI-MANIFESTO.md")
    (folder / "CI-MANIFESTO.md").write_text("# CI Manifesto\n\n## 2. Code Only\n\nBody.\n")
    bundle = tmp_path / "ANTON-CORE-CI-MANIFESTO.md"
    bundle.write_text("# Core CI Manifesto\n\n## 2. Code Only\n\nBody.\n")

    docs, _ = doctrine.catalogue(doctrine.Layers({}, [], {}, [bundle, folder / "CI-MANIFESTO.md"], {}, []))

    assert [(doc.id, doc.description) for doc in docs] == [
        ("ANTON-CORE-CI-MANIFESTO#preamble", "Core CI Manifesto"),
        ("ANTON-CORE-CI-MANIFESTO#2", "2. Code Only"),
        ("CI-MANIFESTO#preamble", "package: CI Manifesto"),
        ("CI-MANIFESTO#2", "package: 2. Code Only"),
    ]


@pytest.mark.feature("package-manifestos-built-in")
def test_homes_rendered_with_no_bundle_carry_the_three_package_manifestos(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import doctrine, render

    _clean_env(monkeypatch)
    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", SHIPPED)
    world["install"]._save_state({})

    homes = {role: render.render_claude(role) for role in ("master", "engineer", "cicd")}
    held = {role: doctrine.record(out)["docs"] for role, out in homes.items() if out}
    for docs in held.values():
        assert len({row["id"] for row in docs}) == len(docs)
    groups = {role: {row["group"] for row in docs} for role, docs in held.items()}
    carried = {role: [name for name in PACKAGE if Path(name).stem in found] for role, found in groups.items()}

    assert carried == {
        "master": PACKAGE,
        "engineer": ENGINEER,
        "cicd": [*PACKAGE[:2], "FASTMCP-MANIFESTO.md"],
    }
