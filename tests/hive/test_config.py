import json
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

SENTINEL = "never-published-value"


@pytest.fixture
def redis():
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


PROBED = ("herdr", "gws", "openbao", "conditions", "crons")


@pytest.fixture(autouse=True)
def probes(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    from scripts.hive import config_probes

    found: dict[str, list[str]] = {section: [] for section in PROBED}
    monkeypatch.setattr(config_probes, "sections", lambda environ: found)
    return found


def checkout(path, url):
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "config").write_text(f'[remote "origin"]\n\turl = {url}\n')
    return path


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, str], Path, Path]:
    from scripts import deps_preflight, install

    home, state = tmp_path / "home", tmp_path / "home" / ".agentihooks"
    state.mkdir(parents=True)
    (state / ".env").write_text(f"BRAIN_URL={SENTINEL}\nexport LANGFUSE_HOST={SENTINEL}\n")
    (state / "langfuse.env").write_text(f"LANGFUSE_SECRET_KEY={SENTINEL}\n")
    (state / "hive.env").write_text(f"AGENTIHOOKS_HIVE_ID={SENTINEL}\n")
    bundle = checkout(tmp_path / "bundle", "git@github.com:Owner/Bundle.git")
    for name in ("frontend", "brain"):
        profile = bundle / "profiles" / name
        profile.mkdir(parents=True)
        (profile / "CLAUDE.md").write_text(name)
    linked = tmp_path / "brain"
    linked.mkdir()
    (linked / "CLAUDE.md").write_text("brain")
    (state / "state.json").write_text(
        json.dumps(
            {
                "bundle": {"path": str(bundle)},
                "linked_profiles": [{"name": "brain", "path": str(linked)}],
                "managed_mcp_servers": ["serena", "agentihooks"],
                "targets": {"global": {"claude": {"profile": "frontend"}}},
            }
        )
    )
    for root in (home / ".claude", bundle / "profiles" / "frontend" / ".claude"):
        for name in ("worktrees.md", "durability.md"):
            (root / "rules").mkdir(parents=True, exist_ok=True)
            (root / "rules" / name).write_text(name)
        for name in ("handoff", "dev-cycle"):
            (root / "skills" / name).mkdir(parents=True)
            (root / "skills" / name / "SKILL.md").write_text(name)
    monkeypatch.setattr(install, "PACKAGE_FEATURES_DIR", tmp_path / "features")
    manifest = tmp_path / "deps.json"
    manifest.write_text(
        json.dumps(
            {
                "deps": [
                    {"id": "herdr", "kind": "system", "check": ["herdr"]},
                    {"id": "uv", "kind": "system", "check": ["uv"]},
                ]
            }
        )
    )
    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: manifest)
    monkeypatch.setattr(deps_preflight, "satisfied", lambda dep: dep.id == "herdr")
    environ = {"AH_CC_TOKEN_one": SENTINEL, "AH_CX_TOKEN_two": SENTINEL, "AH_CC_TOKEN_empty": "", "OTHER": SENTINEL}
    return environ, home, state


def test_the_snapshot_names_the_configuration_without_values_or_host_paths(machine):
    from scripts.hive import config

    environ, home, state = machine
    repos = ["/home/worker/dev/agentihooks", "github.com/owner/agentihooks"]
    snapshot = config.snapshot(environ, home, state, repos)
    assert snapshot == {
        "accounts": ["AH_CC_TOKEN_one", "AH_CX_TOKEN_two"],
        "settings": ["BRAIN_URL", "LANGFUSE_HOST", "LANGFUSE_SECRET_KEY"],
        "bundle": ["github.com/owner/bundle"],
        "profiles": ["brain", "frontend"],
        "rules": ["durability.md", "worktrees.md"],
        "skills": ["dev-cycle", "handoff"],
        "mcp": ["agentihooks", "serena"],
        "deps": ["herdr"],
        "repos": ["github.com/owner/agentihooks"],
        **{section: [] for section in PROBED},
        "required": dict.fromkeys(config.required_names(), "missing"),
        "unmanaged": [],
        "role_installs": [],
        "artifact_errors": [],
        "global_profiles": {"claude": "frontend", "codex": "uninstalled"},
    }
    assert SENTINEL not in json.dumps(snapshot)
    assert str(home) not in json.dumps(snapshot)


def test_snapshot_keeps_linked_profiles_outside_the_bundle(machine: tuple[dict[str, str], Path, Path]) -> None:
    from scripts.hive import config

    environ, home, state = machine
    path = state / "state.json"
    installed = json.loads(path.read_text())
    installed["linked_profiles"].append({"name": "linked-only"})
    path.write_text(json.dumps(installed))

    assert config.snapshot(environ, home, state, [])["profiles"] == ["brain", "frontend", "linked-only"]


@pytest.mark.feature("hive-config-managed-artifacts")
def test_an_uninstalled_machine_reports_empty_sections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import deps_preflight
    from scripts.hive import config

    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    assert config.snapshot({}, tmp_path, tmp_path / "state", []) == {section: [] for section in config.SECTIONS} | {
        "required": dict.fromkeys(config.required_names(member=False), "missing"),
        "unmanaged": [],
        "role_installs": [],
        "artifact_errors": ["global profile unknown"],
        "global_profiles": {"claude": "uninstalled", "codex": "uninstalled"},
    }


@pytest.mark.parametrize(
    "manifest",
    [
        "{not json",
        '{"deps": [{"id": "x", "kind": "bogus", "check": ["x"]}]}',
        '{"deps": [{"kind": "system"}]}',
        '{"deps": 7}',
        "[]",
    ],
)
def test_an_unreadable_dependency_manifest_reports_no_dependencies(tmp_path, monkeypatch, manifest):
    from scripts import deps_preflight
    from scripts.hive import config

    path = tmp_path / "deps.json"
    path.write_text(manifest)
    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: path)
    assert config.snapshot({}, tmp_path, tmp_path / "state", [])["deps"] == []


def test_differences_name_every_missing_and_extra_entry_per_section():
    from scripts.hive import config

    base = {section: [] for section in config.SECTIONS} | {"accounts": ["a", "b"], "skills": ["s"]}
    other = {section: [] for section in config.SECTIONS} | {"accounts": ["b", "c"], "skills": ["s"]}
    assert config.differences(base, other) == ["accounts missing a", "accounts extra c"]
    assert config.differences(base, base) == []


def test_publish_writes_the_snapshot_once_until_it_expires(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from scripts.hive import config, registry

    calls = []

    def snapshot(
        environ: dict[str, str], home: Path, state: Path, repos: list[str], shared: frozenset[str]
    ) -> dict[str, list[str]]:
        calls.append((environ, home, state, repos, shared))
        return {"accounts": [f"call-{len(calls)}"]}

    monkeypatch.setattr(config, "snapshot", snapshot)
    monkeypatch.setattr(config.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    registry.register(redis, "pod", "pod", ["github.com/owner/agentihooks"])
    config.publish(redis, "pod", ["github.com/owner/agentihooks"])
    key = f"{registry.key('pod')}:config"
    assert calls == [(os.environ, tmp_path / "home", tmp_path / "state", ["github.com/owner/agentihooks"], frozenset())]
    assert calls[0][0] is os.environ
    assert config.read(redis, "pod") == {"accounts": ["call-1"]}
    assert config.TTL_SECONDS - 5 < redis.ttl(key) <= config.TTL_SECONDS
    redis.expire(key, config.REFRESH_SECONDS + 5)
    config.publish(redis, "pod", [])
    assert config.read(redis, "pod") == {"accounts": ["call-1"]}
    redis.expire(key, config.REFRESH_SECONDS)
    config.publish(redis, "pod", [])
    assert config.read(redis, "pod") == {"accounts": ["call-2"]}
    assert redis.ttl(f"{registry.key('other')}:config") == -2
    assert config.read(redis, "absent") is None


def live(redis, hive_id, snapshot):
    from scripts.hive import registry

    registry.update(redis, hive_id, [f"name={hive_id}"])
    registry.beat(redis, hive_id, {"heartbeat_at": registry_now()})
    if snapshot is not None:
        redis.set(f"{registry.key(hive_id)}:config", json.dumps(snapshot))


def registry_now():
    import time

    return int(time.time() * 1000)


def full(**sections: Any) -> dict[str, Any]:
    from scripts.hive import config

    return (
        {section: [] for section in config.SECTIONS}
        | {
            "global_profiles": {"claude": "default", "codex": "default"},
        }
        | sections
    )


def test_compare_lists_the_base_and_each_live_hive_with_its_differences(redis, monkeypatch, capsys):
    from scripts.hive import cli, registry

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full(accounts=["a", "b"], skills=["s"]))
    live(redis, "pod", full(accounts=["a"], skills=["s"]))
    live(redis, "twin", full(accounts=["a", "b"], skills=["s"]))
    live(redis, "silent", None)
    registry.update(redis, "gone", ["name=gone"])
    redis.set(f"{registry.key('gone')}:config", json.dumps(full()))
    assert cli.main(["compare", "--base", "root"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("root\tbase\taccounts=2 settings=0 bundle=0 profiles=0 rules=0 skills=1")
    assert "pod\tdiffers\taccounts=1 settings=0" in "\n".join(out)
    assert "  accounts missing b" in out
    assert "silent\tno configuration published" in out
    assert any(line.startswith("twin\tequal\t") for line in out)
    assert not any(line.startswith("gone") for line in out)


def test_compare_passes_when_every_live_hive_matches_the_local_base(
    redis: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "root")
    live(redis, "root", full(accounts=["a"]))
    live(redis, "pod", full(accounts=["a"]))
    assert cli.main(["compare"]) == 0
    assert any(line.startswith("pod\tequal\t") for line in capsys.readouterr().out.splitlines())


@pytest.mark.parametrize(("other", "code"), [(None, 1), (full(accounts=["b"]), 1), (full(accounts=["a"]), 0)])
def test_compare_exits_one_for_a_single_silent_or_differing_hive(redis, monkeypatch, other, code):
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full(accounts=["a"]))
    live(redis, "pod", other)
    assert cli.main(["compare", "--base", "root"]) == code


def test_compare_refuses_a_base_that_is_not_live(redis, monkeypatch, capsys):
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "pod", full())
    assert cli.main(["compare", "--base", "absent"]) == 1
    assert "hive compare refused: live hive absent published no configuration" in capsys.readouterr().err


def test_compare_help_names_the_command_and_its_base():
    import argparse

    from scripts.hive import cli

    parser = cli._parser()
    sub = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    assert {choice.dest: choice.help for choice in sub._choices_actions}["compare"] == (
        "List each live hive's configuration against a base hive's"
    )
    base = next(action for action in sub.choices["compare"]._actions if action.dest == "base")
    assert base.help == "The base hive id; defaults to this machine's hive"


def test_compare_refuses_a_base_without_a_published_configuration(redis, monkeypatch, capsys):
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", None)
    assert cli.main(["compare", "--base", "root"]) == 1
    assert "hive compare refused: live hive root published no configuration" in capsys.readouterr().err


@pytest.mark.feature("hive-config-parity-sections")
def test_the_snapshot_publishes_each_probe_section(
    machine: tuple[dict[str, str], Path, Path], probes: dict[str, list[str]]
) -> None:
    from scripts.hive import config

    environ, home, state = machine
    probes |= {"herdr": ["server=answers", "version=0.9.4"], "crons": ["master@slug */30 * * * *"]}
    found = config.snapshot(environ, home, state, [])
    assert {section: found[section] for section in PROBED} == probes
    assert set(PROBED) <= set(config.SECTIONS)


@pytest.mark.feature("hive-config-parity-sections")
def test_differences_read_a_section_an_older_release_never_published_as_empty() -> None:
    from scripts.hive import config

    base = full(crons=["master@slug */30 * * * *"], accounts=["a"])
    older = {"accounts": ["a"], "settings": [], "bundle": [], "profiles": [], "rules": [], "skills": []}
    assert config.differences(base, older) == [
        "crons missing master@slug */30 * * * *",
        "profiles global claude missing default",
        "profiles global claude extra unavailable",
        "profiles global codex missing default",
        "profiles global codex extra unavailable",
    ]
    assert config.differences(older, base) == [
        "crons extra master@slug */30 * * * *",
        "profiles global claude missing unavailable",
        "profiles global claude extra default",
        "profiles global codex missing unavailable",
        "profiles global codex extra default",
    ]
    assert config.summary(older).endswith("herdr=0 gws=0 openbao=0 conditions=0 crons=0")


@pytest.mark.feature("hive-config-parity-sections")
def test_differences_and_summary_grade_only_the_chosen_sections() -> None:
    from scripts.hive import config

    base = full(accounts=["a"], gws=["installed=yes", "login=ok"])
    other = full(accounts=["b"], gws=["installed=yes", "login=signed out"])
    assert config.differences(base, other, ("gws",)) == ["gws missing login=ok", "gws extra login=signed out"]
    assert config.summary(base, ("gws", "crons")) == "gws=2 crons=0"


@pytest.mark.feature("hive-config-parity-sections")
def test_compare_names_a_missing_cron_and_exits_one(redis, monkeypatch, capsys) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full(crons=["master@slug */30 * * * *"], herdr=["server=answers"]))
    live(redis, "vm", full(herdr=["server=answers"]))
    assert cli.main(["compare", "--base", "root"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].endswith("herdr=1 gws=0 openbao=0 conditions=0 crons=1")
    assert any(line.startswith("vm\tdiffers\t") for line in out)
    assert "  crons missing master@slug */30 * * * *" in out


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("section", ["profiles", "rules", "skills"])
def test_compare_lists_unmanaged_and_role_information_without_global_differences(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], section: str
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full(unmanaged=["rules local.md"], role_installs=["claude engineer complete"]))
    live(redis, "vm", full(unmanaged=[], role_installs=["codex master complete"]))
    assert cli.main(["compare", "--base", "root", "--sections", section]) == 0
    out = capsys.readouterr().out
    assert "vm\tequal\t" in out
    assert "root info unmanaged rules local.md" in out
    assert "root info role claude engineer complete" in out
    assert "role codex master complete" in out


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("broken", ["root", "vm"])
def test_compare_fails_on_source_traced_installation_errors_even_when_names_match(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], broken: str
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    for name in ("root", "vm"):
        live(redis, name, full(artifact_errors=["global rules missing shared.md"] if name == broken else []))
    assert cli.main(["compare", "--base", "root"]) == 1
    assert "global rules missing shared.md" in capsys.readouterr().out


@pytest.mark.feature("hive-config-parity-sections")
def test_compare_rejects_matching_unknown_cron_capability(
    redis: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    for name in ("root", "vm"):
        live(redis, name, full(crons=["unknown"]))
    assert cli.main(["compare", "--base", "root", "--sections", "crons"]) == 1
    assert "crons scheduler capability unknown" in capsys.readouterr().out
    assert cli.main(["compare", "--base", "root", "--sections", "herdr"]) == 0


@pytest.mark.feature("hive-config-parity-sections")
def test_cron_capability_failures_name_unknown_and_accept_absent_older_data() -> None:
    from scripts.hive import config

    assert config.failures({}, ("crons",)) == []
    assert config.failures({"crons": ["unknown"]}, ("crons",)) == ["crons scheduler capability unknown"]
    assert config.failures({"crons": ["unknown"]}, ("herdr",)) == []


@pytest.mark.feature("hive-config-managed-artifacts")
def test_compare_rejects_unavailable_declared_source_even_when_names_match(
    redis: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full())
    live(redis, "vm", full(artifact_errors=["global source shared_bundle unavailable"]))
    assert cli.main(["compare", "--base", "root", "--sections", "skills"]) == 1
    assert "global source shared_bundle unavailable" in capsys.readouterr().out


@pytest.mark.feature("hive-config-managed-artifacts")
def test_compare_reads_global_profiles_without_upgrading_a_hive(
    redis: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hive import cli, config

    def publish(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("comparison attempted a hive write")

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(config, "publish", publish)
    live(redis, "root", full(global_profiles={"claude": "anton,brain", "codex": "anton,brain"}))
    live(redis, "vm", full(global_profiles={"claude": "default", "codex": "engineer,brain"}))
    assert cli.main(["compare", "--base", "root", "--sections", "profiles"]) == 1
    out = capsys.readouterr().out
    assert "vm global claude default" in out
    assert "vm global codex engineer,brain" in out
    assert "profiles global claude missing anton,brain" in out
    assert "profiles global codex extra engineer,brain" in out
    assert cli.main(["compare", "--base", "root", "--sections", "herdr"]) == 0


@pytest.mark.feature("hive-config-managed-artifacts")
def test_compare_names_an_older_global_profile_report_as_unavailable(
    redis: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    older = full()
    older.pop("global_profiles")
    live(redis, "root", full())
    live(redis, "vm", older)
    assert cli.main(["compare", "--base", "root", "--sections", "profiles"]) == 1
    assert "profiles global codex unavailable" in capsys.readouterr().out


@pytest.mark.feature("hive-config-parity-sections")
def test_compare_sections_filter_ignores_accounts_and_exits_zero(redis, monkeypatch, capsys) -> None:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    live(redis, "root", full(accounts=["a"], crons=["c"], openbao=["address=set"]))
    live(redis, "vm", full(accounts=["b"], crons=["c"], openbao=["address=set"]))
    assert cli.main(["compare", "--base", "root", "--sections", "openbao,crons"]) == 0
    assert capsys.readouterr().out.splitlines() == ["root\tbase\topenbao=1 crons=1", "vm\tequal\topenbao=1 crons=1"]
    assert cli.main(["compare", "--base", "root", "--sections", "accounts"]) == 1


@pytest.mark.feature("hive-config-parity-sections")
@pytest.mark.parametrize(
    ("chosen", "refusal"),
    [("crons,nope,bad", "unknown section nope, bad; choose from {}"), (" , ", "name at least one section from {}")],
)
def test_compare_refuses_an_unknown_section(redis, monkeypatch, capsys, chosen: str, refusal: str) -> None:
    from scripts.hive import cli, config

    refusal = refusal.format(",".join(config.SECTIONS))

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["compare", "--sections", chosen])
    assert exit_info.value.code == 2
    assert refusal in capsys.readouterr().err


@pytest.mark.feature("hive-config-parity-sections")
def test_compare_help_describes_the_sections_filter(monkeypatch, capsys) -> None:
    from scripts.hive import cli

    monkeypatch.setenv("COLUMNS", "400")
    with pytest.raises(SystemExit):
        cli.main(["compare", "--help"])
    assert (
        " Comma separated sections to grade and summarise, such as herdr,gws,openbao,conditions,crons; "
        "every one if omitted " in f" {' '.join(capsys.readouterr().out.split())} "
    )
