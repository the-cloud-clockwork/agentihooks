"""agentihooks doctrine check and lookup over rendered homes."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from hooks import config
from scripts.doctrine import cli
from scripts.profiles import compiled, doctrine, doctrine_check, manifestos, sidecar
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.profiles.test_doctrine_sidecar import SIDECAR, _render
from tests.profiles.test_native_install import TARGETS, _install, _persona, _skills
from tests.profiles.test_native_install import machine as machine
from tests.profiles.test_rendered_homes import _rendered, _switch
from tests.profiles.test_rendered_homes import fleet_world as fleet_world
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world


def _check(home: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = cli.main(["check", "--home", str(home)])
    return code, capsys.readouterr().out


def _with_rule(world: dict[str, Path], text: str) -> Path:
    from scripts.profiles import render

    _write(world["bundle"] / ".claude" / "rules" / "named.md", text)
    disclose(world["profiles"])
    home = render.render_claude("engineer")
    assert home is not None
    return home


@pytest.mark.feature("profile-doctrine-check")
def test_a_clean_home_passes_and_reports_every_budget(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    home = _render(doctrine_world, SIDECAR)

    code, out = _check(home, capsys)

    assert code == 0
    rows = {line.split()[0]: line for line in out.splitlines()}
    assert list(rows) == ["kernel", "role", "trigger", "digest", "instructions", "opening", "0"]
    persona = len((home / "CLAUDE.md").read_text())
    kernel, role, trigger = (int(rows[name].split()[1]) for name in ("kernel", "role", "trigger"))
    assert kernel + role + trigger == persona
    text = (home / "CLAUDE.md").read_text()
    loaded = text[text.index("<!-- profile: package:engineer -->") : text.index("# Rules for matching paths")]
    assert role == len(loaded.removesuffix("\n\n---\n\n"))
    assert role > 0 and trigger > 0
    assert rows["digest"].split()[1] == str(len("Fix in a worktree, never on the target."))
    assert out.splitlines()[-1] == "0 faults"


@pytest.mark.feature("profile-doctrine-check")
def test_a_home_over_its_budgets_is_reported_and_fails(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    long = SIDECAR.replace("Fix in a worktree, never on the target.", "d" * 401)
    long = long.replace("Read a doctrine section before the first change it covers.", "i" * 2001)
    claude = doctrine_world["profiles"] / "engineer" / "CLAUDE.md"
    claude.write_text("r" * 4001)

    code, out = _check(_render(doctrine_world, long), capsys)

    assert code == 1
    over = [line.split()[0] for line in out.splitlines() if line.endswith("over budget")]
    assert over == ["role", "digest", "instructions", "opening"]
    assert out.splitlines()[-1] == "3 faults"


@pytest.mark.feature("profile-doctrine-check")
def test_a_home_that_is_not_compiled_gets_a_note_for_a_role_over_its_budget(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    claude = doctrine_world["profiles"] / "engineer" / "CLAUDE.md"
    claude.write_text("r" * 4001)

    code, out = _check(_render(doctrine_world, SIDECAR), capsys)

    assert code == 0
    assert [line.split()[0] for line in out.splitlines() if line.endswith("over budget")] == ["role"]
    told = [line for line in out.splitlines() if line.startswith(("FAULT", "NOTE"))]
    assert len(told) == 1 and told[0].startswith("NOTE: the role output holds ") and told[0].endswith(", over 4000")
    assert out.splitlines()[-1] == "0 faults"


@pytest.mark.feature("profile-doctrine-check")
def test_a_compiled_home_without_its_trigger_table_still_faults_on_a_kernel_over_its_budget(
    fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _switch(monkeypatch, True)
    home = _rendered()
    (home / compiled.TRIGGERS).unlink()
    start = home / "CLAUDE.md"
    start.write_text(start.read_text() + "k" * 12_001)

    code, out = _check(home, capsys)

    assert code == 1
    told = [line for line in out.splitlines() if "the kernel output holds" in line]
    assert len(told) == 1 and told[0].startswith("FAULT: ")


@pytest.mark.feature("profile-doctrine-check")
def test_role_size_counts_characters_not_bytes(disclosed: Path, doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import doctrine_check, render

    before = doctrine_check.measured(disclosed)["role"]
    claude = doctrine_world["profiles"] / "engineer" / "CLAUDE.md"
    claude.write_text(claude.read_text().rstrip("\n") + "é§—\n")
    _commit(doctrine_world["bundle"], "wide")
    home = render.render_claude("engineer")
    assert home is not None

    assert doctrine_check.measured(home)["role"] == before + 3


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize(
    ("persona", "start"),
    [
        ("<!-- profile: package:engineer -->\n", 0),
        ("kernel\n<!-- profile: package:engineer -->\n# Role rules\n", 7),
        ("kernel\n# Role rules\n\ntext", 7),
        ("kernel\n# Role rules", 7),
        ("see <!-- profile: package:engineer -->", None),
        ("<!-- profile:package:engineer -->", None),
        ("see # Role rules", None),
        ("## Role rules", None),
        ("# Role rules of the swarm", None),
        ("# Role rules ", None),
        ("# role rules", None),
    ],
)
def test_the_role_starts_at_a_profile_comment_or_the_role_rules_line(persona: str, start: int | None) -> None:
    found = doctrine_check.ROLE.search(persona)
    assert (found.start() if found else None) == start


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize(
    ("text", "fault"),
    [
        ("`gone_guard.py` refuses it.\n", "rule/named names the guard gone_guard, which no layer has"),
        ("`old_lockdown` refuses it.\n", "rule/named names the guard old_lockdown, which no layer has"),
        ("`branch_guard.py` and `named_here_guard` refuse it.\n", ""),
        ("```\n`gone_guard`\n```\n", ""),
    ],
)
def test_a_guard_a_doc_names_must_exist(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str], text: str, fault: str
) -> None:
    folder = doctrine_world["bundle"] / ".claude" / "conditions"
    _write(folder / "pre-bash-named_here_guard.py", "print('{}')\n")

    code, out = _check(_with_rule(doctrine_world, text), capsys)

    assert code == (1 if fault else 0)
    assert [line for line in out.splitlines() if line.startswith("FAULT")] == ([f"FAULT: {fault}"] if fault else [])


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize(
    ("link", "fault"),
    [
        ("references/gone.md", "skill/pkg-skill links the missing file references/gone.md"),
        ("../../outside.md", "skill/pkg-skill links the unsafe path ../../outside.md"),
        ("scripts/run.sh", ""),
        ("scripts/run.sh#top", ""),
        ("https://example.com/x.md", ""),
        ("#section", ""),
    ],
)
def test_a_file_a_skill_links_must_exist_inside_it(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str], link: str, fault: str
) -> None:
    skill = doctrine_world["package"] / "skills" / "pkg-skill" / "SKILL.md"
    skill.write_text(f"{skill.read_text()}\nRead [it]({link}), not `[a](b.md)`.\n")

    code, out = _check(_with_rule(doctrine_world, "Plain.\n"), capsys)

    assert code == (1 if fault else 0)
    assert [line for line in out.splitlines() if line.startswith("FAULT")] == ([f"FAULT: {fault}"] if fault else [])


@pytest.mark.feature("profile-doctrine-check")
def test_an_ambiguous_citation_in_a_doc_is_a_fault(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    other = "# Base — CI Manifesto\n\n## 2.1 Fast Lane\n\nOTHER MARKER\n"
    _write(doctrine_world["bundle"] / "manifestos" / "BASE-CI-MANIFESTO.md", other)

    code, out = _check(_with_rule(doctrine_world, "The CI Manifesto §2.1 and CI Manifesto §5 hold.\n"), capsys)

    assert code == 1
    faults = [line for line in out.splitlines() if line.startswith("FAULT")]
    assert len(faults) == 1
    assert "rule/named" in faults[0]
    assert "ANTON-CORE-CI-MANIFESTO#2.1, BASE-CI-MANIFESTO#2.1" in faults[0]


@pytest.mark.feature("profile-doctrine-check")
def test_a_citation_of_a_number_its_manifesto_does_not_hold_is_a_fault(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifesto = doctrine_world["bundle"] / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md"
    manifesto.write_text(manifesto.read_text().replace("### Sub\n", "### 2.1.4 Sub\n"))
    cited = "See the CI Manifesto §99, CI Manifesto §2.1.4, CI Manifesto §5 and Other Manifesto §7.\n"

    code, out = _check(_with_rule(doctrine_world, cited), capsys)

    assert code == 1
    assert [line for line in out.splitlines() if line.startswith("FAULT")] == [
        "FAULT: rule/named cites CI Manifesto §99, which it does not hold"
    ]


@pytest.mark.feature("profile-doctrine-check")
def test_a_layer_named_only_by_the_environment_holds_its_guards(
    doctrine_world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks.context import profile_chain

    shared = tmp_path / "shared-layer"
    _write(shared / ".claude" / "conditions" / "pre-bash-shared_here_guard.py", "print('{}')\n")
    monkeypatch.setenv(profile_chain.SHARED_BUNDLE_ENV, str(shared))
    home = _with_rule(doctrine_world, "`shared_here_guard` refuses it.\n")

    assert _check(home, capsys)[0] == 0
    monkeypatch.delenv(profile_chain.SHARED_BUNDLE_ENV)
    assert _check(home, capsys)[0] == 1


@pytest.mark.feature("profile-doctrine-check")
def test_a_digest_and_the_instructions_are_checked_as_documents(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    text = SIDECAR.replace("never on the target.", "says `gone_guard`.").replace("Read a", "Mind `old_guard`. Read a")

    code, out = _check(_render(doctrine_world, text), capsys)

    assert code == 1
    assert "FAULT: the digest of ANTON-CORE-CI-MANIFESTO#2.1 names the guard gone_guard, which no layer has" in out
    assert "FAULT: the instructions text names the guard old_guard, which no layer has" in out


@pytest.mark.feature("profile-doctrine-check")
def test_a_sidecar_enforcement_or_asset_gone_after_the_render_is_a_fault(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    home = _render(doctrine_world, SIDECAR)
    (doctrine_world["bundle"] / "enforcements.json").write_text(json.dumps({"enforcements": []}))
    asset = doctrine.record(home)["sidecar"]["sections"]["ANTON-CORE-CI-MANIFESTO#2.1"]["assets"]["templates/change.md"]
    (home / asset).unlink()

    code, out = _check(home, capsys)

    assert code == 1
    assert "FAULT: ANTON-CORE-CI-MANIFESTO#2.1 names the enforcement no-live-patches, which no layer has" in out
    assert "FAULT: ANTON-CORE-CI-MANIFESTO#2.1 names the missing asset templates/change.md" in out
    assert out.splitlines()[-1] == "2 faults"


@pytest.mark.feature("profile-doctrine-check")
def test_an_inline_home_is_checked_too(doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.profiles import render

    clean = render.render_claude("engineer")
    assert clean is not None
    assert _check(clean, capsys)[0] == 0
    _write(doctrine_world["bundle"] / ".claude" / "rules" / "named.md", "`gone_guard` refuses it.\n")
    _commit(doctrine_world["bundle"], "name a guard")
    home = render.render_claude("engineer")
    assert home is not None

    code, out = _check(home, capsys)

    assert code == 1
    assert "FAULT: persona names the guard gone_guard, which no layer has" in out


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize("role", manifestos.roles())
def test_every_packaged_role_has_no_fault_and_a_note_on_its_size_with_no_bundle(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], role: str
) -> None:
    from scripts.profiles import render

    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", sidecar.PACKAGE / "manifestos")
    world["install"]._save_state({})
    home = render.render_claude(role)
    assert home is not None

    code, out = _check(home, capsys)

    size = len((home / "CLAUDE.md").read_text())
    faults = [line for line in out.splitlines() if line.startswith("FAULT")]
    notes = [line for line in out.splitlines() if line.startswith("NOTE: the kernel output")]
    over = [f"NOTE: the kernel output holds {size} characters, over 12000"] if size > 12_000 else []
    assert (code, faults, notes) == (0, [], over)


@pytest.mark.feature("profile-doctrine-check")
def test_a_folder_that_is_no_profile_home_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check", "--home", str(tmp_path)]) == 1
    assert f"{tmp_path} holds no rendered persona" in capsys.readouterr().err


LINKED_FAULT = "FAULT: rule/linked-rule names the enforcement linked-reminder, which no layer has"


@pytest.fixture
def linked(machine: Any, doctrine_world: dict[str, Path], tmp_path: Path) -> Path:
    """A linked profile whose sidecar names a reminder only this profile defines, beside a disclosed bundle chain."""
    root = tmp_path / "kernel" / "profiles" / "dc-linked"
    _write(root / "profile.yml", "name: dc-linked\n")
    _write(root / ".claude" / "rules" / "linked-rule.md", "LINKED RULE MARKER\n")
    _write(root / ".claude" / "conditions" / "pre-bash-linked_here_guard.py", "print('{}')\n")
    _write(root / "doctrine.yaml", "version: 1\nsections:\n  rule/linked-rule:\n    enforcements: [linked-reminder]\n")
    _write(root / "enforcements.json", json.dumps({"enforcements": [{"id": "linked-reminder"}]}))
    state = machine._load_state()
    state["linked_profiles"] = [{"name": "dc-linked", "path": str(root)}]
    machine._save_state(state)
    disclose(doctrine_world["profiles"])
    return root


def _installed(machine: Any, target: str, chain: str, capsys: pytest.CaptureFixture[str]) -> Path:
    _install(machine, target, chain)
    capsys.readouterr()
    return _persona(target).parent


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize("target", TARGETS)
def test_an_installed_home_holds_what_the_linked_profile_of_its_chain_defines(
    machine: Any, linked: Path, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    code, out = _check(_installed(machine, target, "engineer,dc-linked", capsys), capsys)

    assert (code, out.splitlines()[-1]) == (0, "0 faults")


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize("target", TARGETS)
def test_an_enforcement_no_layer_of_an_installed_home_defines_is_a_fault(
    machine: Any, linked: Path, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    home = _installed(machine, target, "engineer,dc-linked", capsys)
    (linked / "enforcements.json").write_text(json.dumps({"enforcements": []}))

    code, out = _check(home, capsys)

    assert code == 1
    assert [line for line in out.splitlines() if line.startswith("FAULT")] == [LINKED_FAULT]


@pytest.mark.feature("profile-doctrine-check")
def test_a_linked_profile_outside_the_installed_chain_defines_nothing(
    machine: Any, doctrine_world: dict[str, Path], linked: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(doctrine_world["bundle"] / ".claude" / "rules" / "named.md", "`linked_here_guard` refuses it.\n")
    _installed(machine, "codex", "engineer,dc-linked", capsys)

    code, out = _check(_installed(machine, "claude", "engineer", capsys), capsys)

    assert code == 1
    assert "FAULT: rule/named names the guard linked_here_guard, which no layer has" in out


NOTES_FAULT = "FAULT: skill/eng-skill links the missing file notes.md"


@pytest.fixture
def linking(machine: Any, doctrine_world: dict[str, Path]) -> Any:
    """A disclosed chain whose front door skill and deferred skill each link a file they ship."""
    front = doctrine_world["profiles"] / "engineer" / ".claude" / "skills" / "eng-skill"
    _write(front / "SKILL.md", "---\nname: eng-skill\n---\n\nRead [the notes](notes.md).\n")
    _write(front / "notes.md", "NOTES MARKER\n")
    deferred = doctrine_world["package"] / "skills" / "pkg-skill" / "SKILL.md"
    deferred.write_text(f"{deferred.read_text()}\nRun [it](scripts/run.sh).\n")
    disclose(doctrine_world["profiles"])
    return machine


def _faults_of(home: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in _check(home, capsys)[1].splitlines() if line.startswith("FAULT")]


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize("session", ["", "rendered-elsewhere"])
def test_the_plain_codex_home_finds_its_skills_where_the_installer_puts_them(
    linking: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], session: str
) -> None:
    home = _installed(linking, "codex", "engineer", capsys)
    if session:
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / session))

    code, out = _check(home, capsys)

    assert (_skills("codex") / "eng-skill" / "notes.md").is_file()
    assert not (home / "skills" / "eng-skill").exists()
    assert (code, out.splitlines()[-1]) == (0, "0 faults")


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize("whole", [False, True])
def test_a_skill_taken_from_the_plain_codex_home_is_the_only_fault(
    linking: Any, capsys: pytest.CaptureFixture[str], whole: bool
) -> None:
    home = _installed(linking, "codex", "engineer", capsys)
    skill = _skills("codex") / "eng-skill"
    if whole:
        shutil.rmtree(skill)
    else:
        (skill / "notes.md").unlink()

    assert _faults_of(home, capsys) == [NOTES_FAULT]


@pytest.mark.feature("profile-doctrine-check")
def test_the_plain_codex_home_installed_by_its_name_is_checked_with_the_skills_it_keeps(
    linking: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(Path.home() / ".codex"))
    home = _installed(linking, "codex", "engineer", capsys)
    monkeypatch.delenv("CODEX_HOME")
    assert not (_skills("codex") / "eng-skill").exists()
    assert _faults_of(home, capsys) == []

    (home / "skills" / "eng-skill" / "notes.md").unlink()

    assert _faults_of(home, capsys) == [NOTES_FAULT]


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize("named", [False, True])
def test_a_copilot_home_finds_its_skills_where_the_installer_puts_them(
    linking: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], named: bool
) -> None:
    home = tmp_path / "copilot-elsewhere" if named else _persona("copilot").parent
    if named:
        monkeypatch.setenv("COPILOT_HOME", str(home))
    _installed(linking, "copilot", "engineer", capsys)
    monkeypatch.delenv("COPILOT_HOME", raising=False)
    assert not (home / "skills" / "eng-skill").exists()
    assert _faults_of(home, capsys) == []

    (_skills("copilot") / "eng-skill" / "notes.md").unlink()

    assert _faults_of(home, capsys) == [NOTES_FAULT]


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize("kept", ["installed claude", "rendered codex", "rendered copilot"])
def test_a_home_that_keeps_its_own_skills_is_not_checked_against_the_shared_folder(
    linking: Any, capsys: pytest.CaptureFixture[str], kept: str
) -> None:
    from scripts.profiles import render

    how, target = kept.split()
    renders = {"codex": render.render_codex, "copilot": render.render_copilot}
    home = renders[target]("engineer") if how == "rendered" else _installed(linking, target, "engineer", capsys)
    assert home is not None
    assert _faults_of(home, capsys) == []
    _write(_skills("codex") / "eng-skill" / "notes.md", "ANOTHER INSTALL\n")
    (home / "skills" / "eng-skill" / "notes.md").unlink()

    assert _faults_of(home, capsys) == [NOTES_FAULT]


@pytest.mark.feature("profile-doctrine-lookup")
def test_lookup_ranks_the_closest_document_first(disclosed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["lookup", "fast", "lane", "--home", str(disclosed)]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("ANTON-CORE-CI-MANIFESTO#2.1 — 2.1 Fast Lane")
    assert cli.main(["lookup", "marker", "--limit", "2", "--home", str(disclosed)]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2


@pytest.mark.feature("profile-doctrine-lookup")
def test_lookup_breaks_ties_by_id_and_says_when_nothing_matches(
    disclosed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.profiles import doctrine_check

    texts = {"b": "same words", "a": "same words", "c": "other"}

    assert [found for found, _ in doctrine_check.rank(texts, "same words")] == ["a", "b"]
    assert cli.main(["lookup", "zebra", "--home", str(disclosed)]) == 1
    assert "no document matches zebra" in capsys.readouterr().err


@pytest.fixture
def digest_home(doctrine_world: dict[str, Path]) -> Path:
    manifesto = doctrine_world["bundle"] / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md"
    manifesto.write_text(
        manifesto.read_text()
        + "\n## 3.1 Branch creation\nCreate an isolated branch.\n"
        + "\n## 3.2 Other branches\nKeep changes separate.\n"
    )
    return _render(
        doctrine_world,
        SIDECAR
        + "  CI Manifesto §3.1:\n    digest: worktree off dev\n"
        + "  CI Manifesto §3.2:\n    digest: worktree\n",
    )


@pytest.mark.feature("profile-doctrine-lookup")
@pytest.mark.parametrize("query", ["worktree off dev", "WORKTREE / off / DEV"])
def test_lookup_searches_section_digests_first(
    digest_home: Path, query: str, capsys: pytest.CaptureFixture[str]
) -> None:
    results = doctrine_check.search(digest_home, query, 10)
    assert [key for key, _ in results] == [
        "ANTON-CORE-CI-MANIFESTO#3.1",
        "ANTON-CORE-CI-MANIFESTO#3.2",
        "ANTON-CORE-CI-MANIFESTO#2.1",
    ]
    assert cli.main(["lookup", query, "--limit", "1", "--home", str(digest_home)]) == 0
    assert capsys.readouterr().out.startswith("ANTON-CORE-CI-MANIFESTO#3.1 — 3.1 Branch creation")


@pytest.mark.feature("profile-doctrine-lookup")
def test_lookup_empty_query_returns_no_documents(digest_home: Path) -> None:
    assert doctrine_check.search(digest_home, "", 10) == []
    assert doctrine_check.search(digest_home, " / ", 10) == []


@pytest.mark.feature("profile-doctrine-lookup")
def test_lookup_digest_order_repeats_identically(digest_home: Path) -> None:
    first = doctrine_check.search(digest_home, "worktree off dev", 2)
    assert first[0][0] == "ANTON-CORE-CI-MANIFESTO#3.1"
    assert len(first) == 2
    assert all(doctrine_check.search(digest_home, "worktree off dev", 2) == first for _ in range(5))


@pytest.mark.feature("profile-doctrine-lookup")
def test_lookup_without_sidecars_still_searches_title_and_text(disclosed: Path) -> None:
    assert doctrine_check.search(disclosed, "fast lane", 1)[0][0] == "ANTON-CORE-CI-MANIFESTO#2.1"
    assert doctrine_check.search(disclosed, "marker", 2)
