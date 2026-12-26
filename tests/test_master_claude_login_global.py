import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import master_claude_login as login
from scripts import openbao_kv
from scripts.profiles import binding
from scripts.swarm.runtime import HerdrRuntime
from tests.swarm.test_runtime import _passed, validated

MASTER_ACCOUNT = {"emailAddress": "master@example.com"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from scripts.routing import native_login

    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed-settings.json")
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setenv("SWARM_HIVE_ID", "hive-a")
    monkeypatch.setattr(native_login, "check", lambda *_: {"loggedIn": True, "authMethod": "claude.ai"})


@pytest.fixture
def ah(tmp_path, monkeypatch):
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    return tmp_path / "ah"


@pytest.fixture
def rendered(tmp_path):
    out = tmp_path / "profiles" / "master" / "claude"
    out.mkdir(parents=True)
    (out / "settings.json").write_text("{}")
    (out / login.CONFIG).write_text("{}")
    return out


def _environ(rendered, slug):
    return {
        "AGENTIHOOKS_SWARM": slug,
        "AGENTIHOOKS_AGENT_NAME": f"master@{slug}-1",
        "CLAUDE_CONFIG_DIR": str(rendered),
        "AH_CC_TOKEN_workeratexample_com": "x",
    }


def test_several_primary_masters_hold_the_login_at_once_and_one_name_once(ah):
    assert login.claim("master@rig-1", 10, lambda pid: True) == 1
    assert login.claim("master@doctor-1", 20, lambda pid: True) == 2
    holders = json.loads((login.root() / login.OWNER).read_text())["holders"]
    assert holders == {"master@rig-1": 10, "master@doctor-1": 20}
    with pytest.raises(login.LoginRefused, match="^the master login is held by master@rig-1, still running$"):
        login.claim("master@rig-1", 30, lambda pid: True)
    assert login.claim("master@rig-1", 30, lambda pid: pid != 10) == 3


@pytest.mark.parametrize("exclusive", ["", "master@rig-1"])
def test_a_shared_claim_never_invents_an_exclusive_holder(ah, exclusive):
    login.root().mkdir(parents=True)
    held = {"holders": {"XXXX": 10, "master@rig-1": 20}, "epoch": 1}
    if exclusive:
        held["alone"] = exclusive
    login._write(login.root() / login.OWNER, held)
    assert login.claim("master@doctor-1", 30, lambda pid: True) == 2
    assert json.loads((login.root() / login.OWNER).read_text()) == {
        "holders": {"XXXX": 10, "master@rig-1": 20, "master@doctor-1": 30},
        "epoch": 2,
    }


def test_a_front_door_joins_a_legacy_exclusive_live_master(ah, tmp_path, rendered):
    import os

    home = login.build(rendered)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "r"}}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT, "live": "rig"}))
    login.claim("master@rig-1", os.getppid(), alone=True)
    assert login.prepare(_environ(rendered, "doctor"), tmp_path) == (home, "masteratexample_com")
    assert login.holders(login.root()) == {"master@rig-1": os.getppid(), "master@doctor-1": os.getpid()}
    assert "alone" not in json.loads((login.root() / login.OWNER).read_text())
    assert json.loads((home / login.CONFIG).read_text())["live"] == "rig"


def _render(rendered, text):
    (rendered / "CLAUDE.md").write_text(binding.persona(text))
    (rendered.parent / "claude.sources.json").write_text("[]")
    binding.write(rendered, "master", "claude")


def _doctor_home(rendered):
    _render(rendered, "Doctor master.\n")
    home = login.build(rendered)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "r"}}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT}))
    _render(rendered, "Rig master.\n")
    return home


def test_a_second_front_door_reuses_the_live_home_and_rehomes_its_own_report(ah, tmp_path, rendered):
    import os

    home = _doctor_home(rendered)
    login.claim("master@doctor-1", os.getppid())
    report = tmp_path / "report.json"
    binding.request(report, "master", "claude", rendered)
    assert login.prepare({**_environ(rendered, "rig"), binding.REPORT: str(report)}, tmp_path)[0] == home
    assert json.loads(report.read_text())["rendered"] == json.loads((home / binding.FILE).read_text())


@pytest.mark.feature("login-folder-current")
def test_a_master_that_joins_a_held_slot_brings_its_text_to_its_own_render(
    ah: Path, tmp_path: Path, rendered: Path
) -> None:
    import os

    for name in ("kept", "dropped"):
        (rendered / "skills" / name).mkdir(parents=True)
        (rendered / "skills" / name / "SKILL.md").write_text("first")
    (rendered / "rules").mkdir()
    (rendered / "rules" / "one.md").write_text("first")
    home = _doctor_home(rendered)
    login.claim("master@doctor-1", os.getppid())
    (home / "live-session").write_text("keep")
    (home / "skills" / "synced").mkdir()
    (home / "settings.json").write_text('{"modelSettings": {"a": 1}}')
    login_file, folder = (home / login.CREDENTIALS).read_bytes(), home.stat().st_ino
    config = {login.ACCOUNT: MASTER_ACCOUNT, "live": "doctor"}
    (home / login.CONFIG).write_text(json.dumps(config))
    (rendered / "settings.json").write_text('{"model": "opus"}')
    (rendered / "rules" / "one.md").write_text("second")
    (rendered / "skills" / "dropped" / "SKILL.md").unlink()
    (rendered / "skills" / "dropped").rmdir()
    (rendered / "skills" / "added").mkdir()
    (rendered / "skills" / "added" / "SKILL.md").write_text("second")
    (rendered / "keybindings.json").symlink_to(tmp_path / "keys.json")
    (tmp_path / "keys.json").write_text("{}")

    assert login.prepare(_environ(rendered, "rig"), tmp_path)[0] == home

    assert (home / "CLAUDE.md").read_bytes() == (rendered / "CLAUDE.md").read_bytes()
    assert (home / "rules" / "one.md").read_text() == "second"
    assert sorted(path.name for path in (home / "skills").iterdir()) == ["added", "kept", "synced"]
    assert (home / "keybindings.json").readlink() == tmp_path / "keys.json"
    assert json.loads((home / "settings.json").read_text()) == {"model": "opus", "modelSettings": {"a": 1}}
    assert binding.inspect(home, "master", "claude")["home"] == str(home.resolve())
    assert (home / login.CREDENTIALS).read_bytes() == login_file
    assert json.loads((home / login.CONFIG).read_text()) == config
    assert (home / "live-session").read_text() == "keep"
    assert home.stat().st_ino == folder
    assert not (login.root() / "staging").exists()


@pytest.mark.feature("login-folder-current")
def test_a_master_with_other_overlays_leaves_the_text_of_the_slot_it_joins(
    ah: Path, tmp_path: Path, rendered: Path
) -> None:
    import os

    _stamp(rendered, ["brain"])
    home = _doctor_home(rendered)
    login.claim("master@doctor-1", os.getppid())
    before = (home / "CLAUDE.md").read_bytes()
    _stamp(rendered, ["brain", "swarm-brain"])
    login.prepare(_environ(rendered, "rig"), tmp_path)
    assert (home / "CLAUDE.md").read_bytes() == before


def test_a_launch_waits_out_a_running_login_command(ah, tmp_path, rendered):
    import os

    login.claim("agentihooks claude login", os.getppid(), alone=True)
    with pytest.raises(login.LoginRefused, match="^no master claude ai login: run agentihooks claude login --master$"):
        login.prepare(_environ(rendered, "rig"), tmp_path)
    assert not login.home().exists()
    assert login.claim("master@rig-1", 10, lambda pid: pid == 10) == 2


def test_two_front_doors_launch_without_token_fallback_and_share_refreshed_credentials(
    ah, tmp_path, rendered, monkeypatch
):
    import os
    from pathlib import Path

    from scripts import master_login_chain as chain

    _render(rendered, "Master.\n")
    home = login.build(rendered)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "old", "expiresAt": 1}}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT}))
    monkeypatch.setattr(chain, "authorize", lambda *_: pytest.fail("valid stored login must not authorize"))
    first_env = _environ(rendered, "rig")
    with monkeypatch.context() as patch:
        patch.setattr(login.os, "getpid", os.getppid)
        first, first_account = login.prepare_launch(first_env, tmp_path)
    first_child = login.child(first_env, first, first_account)
    refreshed = {login.GRANT: {"refreshToken": "refreshed", "expiresAt": 2}}
    Path(first_child["CLAUDE_CONFIG_DIR"], login.CREDENTIALS).write_text(json.dumps(refreshed))
    stale = {
        "grant": json.dumps({"refreshToken": "old", "expiresAt": 1}),
        "generation": "999",
        "account": json.dumps(MASTER_ACCOUNT),
        "epoch": "0",
    }
    monkeypatch.setattr(login, "stored", lambda bao, number: stale if number == 1 else {})
    second_env = _environ(rendered, "doctor")
    second, second_account = login.prepare_launch(second_env, tmp_path)
    second_child = login.child(second_env, second, second_account)
    assert (first, first_account) == (second, second_account)
    assert first_child["CLAUDE_CONFIG_DIR"] == second_child["CLAUDE_CONFIG_DIR"]
    assert json.loads(Path(second_child["CLAUDE_CONFIG_DIR"], login.CREDENTIALS).read_text()) == refreshed
    assert not any(key.startswith("AH_CC_TOKEN_") for key in second_child)
    assert login.holders(login.root()) == {"master@rig-1": os.getppid(), "master@doctor-1": os.getpid()}


def test_a_failed_shared_login_check_cannot_overwrite_another_holders_refresh(ah, rendered, monkeypatch):
    import os

    from scripts.routing import native_login

    _render(rendered, "Master.\n")
    home = login.build(rendered)
    old = {"refreshToken": "old", "expiresAt": 1}
    refreshed = {"refreshToken": "refreshed", "expiresAt": 2}
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: old}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT}))
    login.claim("master@rig-1", os.getppid())
    login.claim("master@doctor-1", os.getpid())
    monkeypatch.setattr(
        login, "stored", lambda *_: {"grant": json.dumps(old), "account": json.dumps(MASTER_ACCOUNT), "generation": "1"}
    )
    checks = []

    def check(environ, found):
        checks.append(environ["CLAUDE_CONFIG_DIR"])
        if len(checks) == 1:
            (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: refreshed}))
            raise native_login.LoginError(native_login.UNAVAILABLE)
        assert json.loads((home / login.CREDENTIALS).read_text())[login.GRANT] == refreshed

    monkeypatch.setattr(native_login, "check", check)
    assert login.checked(home, _environ(rendered, "doctor"), "masteratexample_com")
    assert checks == [str(home), str(home)]


def _stamp(rendered, overlays):
    (rendered / ".agentihooks-render.json").write_text(
        json.dumps({"chain": ["master", *overlays], "overlays": overlays})
    )


def _process(proc, pid, home):
    root = proc / str(pid)
    root.mkdir(parents=True)
    (root / "comm").write_text("claude")
    (root / "cmdline").write_bytes(b"claude\0")
    (root / "environ").write_bytes(f"CLAUDE_CONFIG_DIR={home}\0AGENTIHOOKS_PROFILE=master\0".encode())


def test_a_front_door_joining_a_live_home_passes_the_overlay_check_on_its_own_render(ah, tmp_path, rendered):
    import os
    import shutil

    from scripts.swarm import launch_check, live_binding
    from scripts.swarm.store import AgentRecord

    _render(rendered, "Rig master.\n")
    _stamp(rendered, ["brain"])
    home = login.build(rendered)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "r"}}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT}))
    login.claim("master@rig-1", os.getppid())
    doctor = tmp_path / "doctor" / "claude"
    shutil.copytree(rendered, doctor)
    shutil.copyfile(rendered.parent / "claude.sources.json", doctor.parent / "claude.sources.json")
    _stamp(doctor, ["brain", "swarm-brain"])
    assert login.prepare(_environ(doctor, "doctor"), tmp_path)[0] == home
    proc = tmp_path / "proc"
    _process(proc, 42, home)
    _process(proc, 43, home)
    rig_miss = {"overlay": {"expected": ["brain", "swarm-brain"], "actual": ["brain"]}}
    for pid, name, missed in ((42, "master@doctor-1", {}), (43, "master@rig-1", rig_miss)):
        facts = live_binding.read(AgentRecord(name, "master", "", harness="claude", profile="master"), pid, proc)
        assert launch_check._overlays(facts, ["brain", "swarm-brain"]) == missed


def test_a_joining_master_passes_the_base_check_on_its_own_chain(ah, tmp_path, rendered):
    import os
    import shutil

    from scripts.swarm import launch_check, live_binding
    from scripts.swarm.store import AgentRecord

    _render(rendered, "Rig master.\n")
    (rendered / ".agentihooks-render.json").write_text(
        json.dumps({"chain": ["rig-base", "brain"], "overlays": ["brain"]})
    )
    home = login.build(rendered)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "r"}}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT}))
    login.claim("master@rig-1", os.getppid())
    doctor = tmp_path / "doctor" / "claude"
    shutil.copytree(rendered, doctor)
    shutil.copyfile(rendered.parent / "claude.sources.json", doctor.parent / "claude.sources.json")
    (doctor / ".agentihooks-render.json").write_text(
        json.dumps({"chain": ["doctor-base", "brain", "swarm-brain"], "overlays": ["brain", "swarm-brain"]})
    )
    assert login.prepare(_environ(doctor, "doctor"), tmp_path)[0] == home
    proc = tmp_path / "proc"
    _process(proc, 42, home)
    joining = AgentRecord("master@doctor-1", "master", "", harness="claude", profile="doctor-base")
    facts = live_binding.read(joining, 42, proc)
    assert launch_check._base(joining, facts, False) == {}
    first = AgentRecord("master@rig-1", "master", "", harness="claude", profile="rig-base")
    assert launch_check._base(first, live_binding.read(first, 42, proc), False) == {}


def test_a_rebuilt_login_home_drops_the_earlier_holders_render_records(ah, rendered):
    _stamp(rendered, ["brain", "swarm-brain"])
    login.root().mkdir(parents=True)
    login._write(login.root() / login.RENDERS, {"master@doctor-1": ["brain"]})
    home = login.build(rendered)
    assert login.rendered_overlays(home, "master@doctor-1") == ["brain", "swarm-brain"]


def _spawn(tmp_path, lane, seat, kind="interactive"):
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    config = SimpleNamespace(
        slug="proof",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={lane: {"agent": "claude"}},
        autonomy="delegate",
    )
    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "requested"))
    runtime.spawn(config, lane, "agent", {"id": lane, "title": "proof", "route_kind": kind, "seat": seat})
    return _passed(seen[0])


def test_the_front_door_master_launches_on_the_master_login(tmp_path):
    assert _spawn(tmp_path, "master", "master@proof")[:2] == ["--route", "claude-ai"]


@pytest.mark.parametrize(("lane", "seat"), [("master", "master-2@proof"), ("eng", "eng-1@proof")])
def test_a_pool_master_and_an_engineer_stay_on_their_routes(tmp_path, lane, seat):
    assert "master-login" not in _spawn(tmp_path, lane, seat)


@pytest.mark.parametrize("kind", ["subscription", "api"])
def test_a_front_door_order_on_an_explicit_route_takes_the_master_login(tmp_path, kind):
    assert _spawn(tmp_path, "master", "master@proof", kind)[:2] == ["--route", "claude-ai"]
