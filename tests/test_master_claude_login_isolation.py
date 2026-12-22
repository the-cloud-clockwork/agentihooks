import json

import pytest

from scripts import master_claude_login as login
from scripts.profiles import binding, render
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

ROLES = ("master", "engineer", "cicd", "planner")


@pytest.fixture
def roles(world, monkeypatch, tmp_path):
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    for name in ROLES:
        _write(world["bundle"] / "profiles" / name / "profile.yml", f"name: {name}\n")
    _write(world["home"] / ".claude" / ".credentials.json", "operator login")
    return world


def _homes():
    for name in ROLES:
        render.render_claude(name)
    return {name: render.profile_dir(name) / "claude" for name in ROLES}


@pytest.mark.feature("render-no-login-credentials")
def test_the_master_login_home_never_touches_the_shared_credential_link(roles):
    homes = _homes()
    operator = roles["home"] / ".claude" / ".credentials.json"
    target = login.build(homes["master"])
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "r"}}))
    assert (homes["master"] / ".credentials.json").readlink() == operator
    for name in ("engineer", "cicd", "planner"):
        assert not (homes[name] / ".credentials.json").is_symlink(), name
    assert operator.read_text() == "operator login"
    assert not (target / login.CREDENTIALS).is_symlink()


def test_no_worker_home_can_reach_the_master_login(roles):
    homes = _homes()
    target = login.build(homes["master"])
    (target / login.CREDENTIALS).write_text("{}")
    master_root = login.root().resolve()
    for name in ("engineer", "cicd", "planner"):
        for path in homes[name].rglob("*"):
            assert master_root not in path.resolve().parents and path.resolve() != master_root, (name, path)


def test_the_master_home_keeps_every_rendered_setting_and_hook(roles):
    homes = _homes()
    target = login.build(homes["master"])
    assert (target / "settings.json").read_bytes() == (homes["master"] / "settings.json").read_bytes()
    assert (target / "CLAUDE.md").read_bytes() == (homes["master"] / "CLAUDE.md").read_bytes()


@pytest.mark.feature("init-master-login-settings")
def test_init_leaves_the_main_claude_settings_unchanged(roles):
    login.build(_homes()["master"])
    main = roles["home"] / ".claude" / "settings.json"
    before = main.read_bytes()
    roles["install"]._rerender_profile_homes("claude")
    assert main.read_bytes() == before


def _compaction_off(world):
    env = {"BUNDLE_FLAG": "1", "DISABLE_AUTO_COMPACT": "true", "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "900000"}
    overrides = {"autoCompactWindow": 900000, "env": env}
    _write(world["bundle"] / ".claude" / "settings.overrides.json", json.dumps(overrides))
    _commit(world["bundle"], "compaction off")


def _compaction(settings):
    env = settings.get("env", {})
    return (
        settings.get("autoCompactWindow"),
        env.get("DISABLE_AUTO_COMPACT"),
        env.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW"),
    )


@pytest.mark.feature("init-master-login-settings")
def test_init_keeps_the_master_login_and_its_own_settings_keys(roles):
    target = login.build(_homes()["master"])
    grant = json.dumps({login.GRANT: {"refreshToken": "r"}})
    (target / login.CREDENTIALS).write_text(grant)
    settings = target / "settings.json"
    own = {"claude-opus-5-5": {"autoCompactWindow": 5}}
    settings.write_text(json.dumps({**json.loads(settings.read_text()), "modelSettings": own}))
    config = (target / login.CONFIG).read_bytes()
    _compaction_off(roles)
    roles["install"]._rerender_profile_homes("claude")
    assert (target / login.CREDENTIALS).read_text() == grant
    assert (target / login.CONFIG).read_bytes() == config
    refreshed = json.loads(settings.read_text())
    assert refreshed["modelSettings"] == own
    assert _compaction(refreshed) == (900000, "true", "900000")


@pytest.mark.feature("init-master-login-settings")
def test_init_brings_new_rendered_settings_into_every_master_login_home(roles, monkeypatch, capsys):
    rendered = _homes()["master"]
    first = login.build(rendered)
    monkeypatch.setenv(login.SLOT_ENV, "2")
    second = login.build(rendered)
    stale = second / "settings.json"
    stale.write_text(json.dumps({**json.loads(stale.read_text()), "droppedByRender": True}))
    (second / ".settings.json.staging").write_text("left by an interrupted refresh")
    _compaction_off(roles)
    roles["install"]._rerender_profile_homes("claude")
    fresh = render.profile_dir("master")
    assert fresh is not None
    expected = (fresh / "claude" / "settings.json").read_bytes()
    assert _compaction(json.loads(expected)) == (900000, "true", "900000")
    out = capsys.readouterr().out
    for target in (first, second):
        assert (target / "settings.json").read_bytes() == expected
        assert f"[OK] Refreshed the master login settings in {target}\n" in out
    assert not (second / ".settings.json.staging").exists()
    assert not login.root(3).exists()


@pytest.mark.feature("init-master-login-settings")
def test_init_adds_a_new_sub_agent_to_a_live_master_login_home_and_keeps_its_own(roles):
    target = login.build(_homes()["master"])
    (target / "agents").mkdir(exist_ok=True)
    own = target / "agents" / "own.md"
    own.write_text("the home's own\n")
    for name in ("own", "reviewer"):
        _write(
            roles["bundle"] / ".claude" / "agents" / f"{name}.md", f"---\nname: {name}\ndescription: d\n---\nbundle\n"
        )
    _commit(roles["bundle"], "two agents")
    roles["install"]._rerender_profile_homes("claude")
    assert (target / "agents" / "reviewer.md").read_text().endswith("bundle\n")
    assert own.read_text() == "the home's own\n"


@pytest.mark.feature("init-master-login-settings")
def test_each_master_login_home_refreshes_on_its_own(roles, monkeypatch):
    rendered = _homes()["master"]
    monkeypatch.setenv(login.SLOT_ENV, "2")
    unbound = login.build(rendered)
    (unbound / binding.FILE).unlink()
    before = (unbound / "settings.json").read_bytes()
    monkeypatch.setenv(login.SLOT_ENV, "3")
    third = login.build(rendered)
    monkeypatch.delenv(login.SLOT_ENV)
    assert login.refresh_settings() == [third / "settings.json"]
    assert (unbound / "settings.json").read_bytes() == before
    assert not login.root(1).exists()


@pytest.mark.feature("init-master-login-settings")
def test_an_unreadable_render_leaves_the_master_login_settings_alone(roles):
    rendered = _homes()["master"]
    target = login.build(rendered)
    before = (target / "settings.json").read_bytes()
    (rendered / "settings.json").write_text("{not json")
    assert login.refresh_settings() == []
    assert (target / "settings.json").read_bytes() == before
