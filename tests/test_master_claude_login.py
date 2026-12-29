import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from hooks.proc import start_time
from scripts import aicode_tokens, openbao_kv
from scripts import master_claude_login as login
from scripts.claude_config import ROUTE_FOLDER
from scripts.profiles import binding
from scripts.routing import master_account, reservation
from scripts.routing.master_account import MasterAccount
from scripts.routing.settings import FileSettings
from tests.renewing_machine import renewing_machine  # noqa: F401

OPERATOR_ACCOUNT = {"emailAddress": "operator@example.com"}
MASTER_ACCOUNT = {"emailAddress": "master@example.com"}
GRANT = {"accessToken": "access", "refreshToken": "refresh", "expiresAt": 2000}
KEYLESS = {"accessToken": "access", "expiresAt": 2000}
SHIPPED_MANAGED = login.MANAGED
STORE = login.SELECTORS[1]


@pytest.fixture(autouse=True)
def no_managed_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed-settings.json")
    monkeypatch.setattr(login, "renewal", lambda bao, number, now: login.stored(bao, number))


@pytest.fixture
def ah(tmp_path, monkeypatch):
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    return tmp_path / "ah"


@pytest.fixture
def rendered(tmp_path):
    operator = tmp_path / "operator"
    operator.mkdir()
    (operator / ".credentials.json").write_text("operator login")
    (operator / "projects").mkdir()
    profile = tmp_path / "profiles" / "master"
    out = profile / "claude"
    out.mkdir(parents=True)
    (out / "settings.json").write_text('{"hooks": {"Stop": []}}')
    (out / "CLAUDE.md").write_text("persona")
    (out / ".claude.json").write_text(json.dumps({"mcpServers": {"a": {}}, login.ACCOUNT: OPERATOR_ACCOUNT}))
    (out / binding.FILE).write_text(json.dumps({"profile": "master", "home": str(out)}))
    (out / ".credentials.json").symlink_to(operator / ".credentials.json")
    (out / "projects").symlink_to(operator / "projects")
    (out / "skills").mkdir()
    (out / "skills" / "one.md").write_text("skill")
    (profile / "claude.sources.json").write_text("[]")
    (profile / "claude.mounts.json").write_text("{}")
    return out


def _login(target, account=MASTER_ACCOUNT, grant=GRANT):
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    config = json.loads((target / login.CONFIG).read_text())
    (target / login.CONFIG).write_text(json.dumps({**config, login.ACCOUNT: account}))


def _folder(ah: Path, name: str = "master@a-1") -> Path:
    return ah / ROUTE_FOLDER / aicode_tokens.slug(name) / "claude"


def _refused(environ: dict[str, str], cwd: Path) -> str:
    with pytest.raises(login.LoginRefused) as refused:
        login.prepare_launch(environ, cwd)
    return str(refused.value)


def test_the_login_is_on_for_every_claude_master_and_for_nobody_else() -> None:
    assert login.enabled("master", "claude") is True
    assert login.enabled("master", "codex") is False
    assert login.enabled("eng", "claude") is False
    assert login.route(True) == ["--route", "master-login"]
    assert login.route(False) == []


def test_signed_in_names_the_account_of_a_stored_master_login(ah: Path) -> None:
    assert login.signed_in() == ""
    login.home().mkdir(parents=True)
    (login.home() / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT}))
    assert login.signed_in() == ""
    (login.home() / login.CREDENTIALS).write_text(json.dumps({login.GRANT: GRANT}))
    assert login.signed_in() == "masteratexample_com"


def test_the_private_home_lives_under_the_agentihooks_home(ah):
    assert login.root() == ah / "master-login"
    assert login.home() == ah / "master-login" / "claude"


def test_build_makes_a_folder_for_the_login_and_takes_nothing_of_the_profile(ah, rendered):
    target = login.build(rendered)
    assert target == login.home()
    assert [path.name for path in target.iterdir()] == [login.CONFIG]
    assert json.loads((target / login.CONFIG).read_text()) == {"mcpServers": {"a": {}}}
    assert sorted(path.name for path in login.root().iterdir()) == ["claude", login.LOCK]
    assert target.stat().st_mode & 0o777 == login.root().stat().st_mode & 0o777 == 0o700
    assert (target / login.CONFIG).stat().st_mode & 0o777 == 0o600
    assert (rendered / login.CREDENTIALS).is_symlink()
    assert (rendered / login.CREDENTIALS).read_text() == "operator login"


def test_a_rebuild_keeps_the_master_login(ah, rendered):
    _login(login.build(rendered))
    target = login.build(rendered)
    assert json.loads((target / login.CREDENTIALS).read_text()) == {login.GRANT: GRANT}
    assert not (target / login.CREDENTIALS).is_symlink()
    assert json.loads((target / login.CONFIG).read_text())[login.ACCOUNT] == MASTER_ACCOUNT
    assert not list(login.root().glob("copy-*"))
    assert (rendered.parent.parent.parent / "operator" / ".credentials.json").read_text() == "operator login"


def test_a_rebuild_never_keeps_a_symlinked_credential_file(ah, rendered, tmp_path):
    target = login.build(rendered)
    (target / login.CREDENTIALS).symlink_to(tmp_path / "operator" / ".credentials.json")
    assert not (login.build(rendered) / login.CREDENTIALS).exists()


def test_build_from_a_bare_folder_still_builds(ah, tmp_path):
    out = tmp_path / "bare" / "claude"
    out.mkdir(parents=True)
    target = login.build(out)
    assert json.loads((target / login.CONFIG).read_text()) == {}
    assert sorted(path.name for path in login.root().iterdir()) == ["claude", login.LOCK]
    assert login.root().stat().st_mode & 0o777 == 0o700


def _settings(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


@pytest.mark.parametrize("where", ["managed", "home", "project", "local"])
@pytest.mark.parametrize(
    ("doc", "said"),
    [
        ({"apiKeyHelper": "/bin/key"}, "sets apiKeyHelper"),
        (
            {"env": {"ANTHROPIC_BASE_URL": "x", "CLAUDE_CODE_USE_BEDROCK": "1"}},
            "sets ANTHROPIC_BASE_URL, CLAUDE_CODE_USE_BEDROCK",
        ),
        ({"env": {"CLAUDE_SECURESTORAGE_CONFIG_DIR": "/elsewhere"}}, "sets CLAUDE_SECURESTORAGE_CONFIG_DIR"),
        ({"env": {"AH_CC_TOKEN_one": "x"}}, "sets AH_CC_TOKEN_one"),
        ({"forceLoginMethod": "console"}, "sets forceLoginMethod console"),
    ],
)
def test_settings_that_reintroduce_a_credential_or_another_login_refuse(tmp_path, where, doc, said):
    target, cwd, managed = tmp_path / "home", tmp_path / "repo", tmp_path / "managed.json"
    path = {
        "managed": managed,
        "home": target / "settings.json",
        "project": cwd / ".claude" / "settings.json",
        "local": cwd / ".claude" / "settings.local.json",
    }[where]
    _settings(path, doc)
    assert login.refusal(target, cwd, managed) == f"{path} {said}"


def test_ordinary_settings_and_missing_files_pass(tmp_path):
    target = tmp_path / "home"
    _settings(
        target / "settings.json", {"env": {"ANTHROPIC_MODEL": "opus", "HOME_X": "1"}, "forceLoginMethod": "claudeai"}
    )
    assert login.refusal(target, tmp_path / "repo", tmp_path / "managed.json") == ""
    assert SHIPPED_MANAGED == Path("/etc/claude-code/managed-settings.json")


def test_the_master_account_needs_its_own_login(tmp_path):
    target = tmp_path / "home"
    target.mkdir()
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT}))
    with pytest.raises(login.LoginRefused, match="^no master claude ai login: run agentihooks claude login --master$"):
        login.account(target, {"AH_CC_TOKEN_w": "x"})
    (target / login.CONFIG).write_text("{}")
    (target / login.CREDENTIALS).write_text("{}")
    with pytest.raises(login.LoginRefused, match="^no master claude ai login"):
        login.account(target, {"AH_CC_TOKEN_w": "x"})


def _home(tmp_path):
    target = tmp_path / "home"
    target.mkdir()
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: MASTER_ACCOUNT}))
    (target / login.CREDENTIALS).write_text("{}")
    return target


def _store(tmp_path):
    return FileSettings(tmp_path / "routing-settings.json")


def _never(environ):
    pytest.fail("settings opened for a login without a worker token")


def _given(store, environ):
    def store_of(seen):
        assert seen is environ
        return store

    return store_of


@pytest.mark.feature("master-login-no-token")
def test_a_login_needs_no_pool_token_and_off_every_worker_token_never_declares(tmp_path: Path) -> None:
    target = _home(tmp_path)
    assert login.account(target, {"ANTHROPIC_BASE_URL": "https://gateway"}, _never) == "masteratexample_com"
    environ = {"AH_CC_TOKEN_workeratexample_com": "x", "AGENTIHOOKS_AGENT_NAME": "master@a-1"}
    assert login.account(target, environ, _never) == "masteratexample_com"


def test_a_login_on_a_worker_token_account_declares_it_master_when_none_is_declared(tmp_path):
    target, store = _home(tmp_path), _store(tmp_path)
    environ = {"AH_CC_TOKEN_masteratexample_com": "x", "AGENTIHOOKS_AGENT_NAME": "master@a-1"}
    assert login.account(target, environ, _given(store, environ)) == "masteratexample_com"
    assert master_account.declared(store, environ)["claude"] == MasterAccount("claude", "masteratexample_com")
    written = [entry for entry in store.history() if entry["key"] == "master-account-claude"]
    assert [(entry["value"], entry["actor"]) for entry in written] == [("masteratexample_com", "master@a-1")]
    assert isinstance(written[0]["at"], float) and written[0]["at"] > 0


def test_a_login_on_the_declared_master_account_keeps_its_declaration(tmp_path):
    target, store = _home(tmp_path), _store(tmp_path)
    environ = {"AH_CC_TOKEN_masteratexample_com": "x", "AGENTIHOOKS_AGENT_NAME": "master@a-1"}
    master_account.declare(store, {"claude": ("masteratexample_com", "max")}, environ, "operator", 1.0)
    written = len(store.history())
    assert login.account(target, environ, _given(store, environ)) == "masteratexample_com"
    assert len(store.history()) == written
    assert master_account.declared(store, environ)["claude"].tier == "max"


def test_a_login_on_another_account_takes_over_its_slot_declaration(tmp_path):
    target, store = _home(tmp_path), _store(tmp_path)
    environ = {"AH_CC_TOKEN_masteratexample_com": "x", "AH_CC_TOKEN_other": "y", "AGENTIHOOKS_AGENT_NAME": "m"}
    master_account.declare(store, {"claude": ("other", None)}, environ, "operator", 1.0)
    assert login.account(target, environ, _given(store, environ)) == "masteratexample_com"
    assert master_account.declared(store, environ)["claude"].slug == "masteratexample_com"


def test_a_declaration_another_login_wrote_first_is_taken_over(tmp_path):
    class Raced(FileSettings):
        def _claim(self, key, value, entry):
            self._write(key, "other", {**entry, "value": "other", "actor": "rival"})
            return super()._claim(key, value, entry)

    target, store = _home(tmp_path), Raced(tmp_path / "routing-settings.json")
    environ = {"AH_CC_TOKEN_masteratexample_com": "x", "AH_CC_TOKEN_other": "y", "AGENTIHOOKS_AGENT_NAME": "m"}
    assert login.account(target, environ, _given(store, environ)) == "masteratexample_com"
    assert master_account.declared(store, environ)["claude"].slug == "masteratexample_com"


def test_a_second_slot_login_on_a_worker_account_keeps_the_first_slot_declaration(tmp_path, monkeypatch):
    monkeypatch.setenv(login.SLOT_ENV, "2")
    target, store = _home(tmp_path), _store(tmp_path)
    environ = {"AH_CC_TOKEN_masteratexample_com": "x", "AH_CC_TOKEN_other": "y", "AGENTIHOOKS_AGENT_NAME": "m"}
    master_account.declare(store, {"claude": ("other", None)}, environ, "operator", 1.0)
    assert login.account(target, environ, _given(store, environ)) == "masteratexample_com"
    assert master_account.declared(store, environ)["claude"].slug == "other"
    assert store.all()["master-account-claude-2"] == "masteratexample_com"


def test_the_settings_store_follows_the_routing_store(tmp_path, monkeypatch):
    from scripts.routing import place

    environ, client, opened = {"AGENTIHOOKS_HOME": str(tmp_path)}, object(), []
    monkeypatch.setattr(place, "_client", lambda seen: client if seen is environ else None)
    monkeypatch.setattr(login, "open_store", lambda *args: opened.append(args) or "store")
    assert login.routing_store(environ) == "store"
    assert opened == [(client, environ)]


def test_the_login_claims_the_claude_master_with_its_environment_and_name(tmp_path, monkeypatch):
    claimed = []
    monkeypatch.setattr(master_account, "claim", lambda *args: claimed.append(args) or "masteratexample_com")
    environ = {"AH_CC_TOKEN_masteratexample_com": "x", "AGENTIHOOKS_AGENT_NAME": "master@a-1"}
    store = _store(tmp_path)
    login.account(_home(tmp_path), environ, _given(store, environ))
    ((seen_store, harness, slug, seen_environ, actor, at),) = claimed
    assert (seen_store, harness, slug, seen_environ, actor) == (
        store,
        "claude",
        "masteratexample_com",
        environ,
        "master@a-1",
    )
    assert isinstance(at, float) and at > 0


def test_the_child_drops_routed_and_api_credentials_and_pins_both_selectors(tmp_path):
    inherited = {
        "HOME": "/home/op",
        "ANTHROPIC_MODEL": "opus",
        "AGENTIHOOKS_PROFILE_REPORT": "/run/report",
        "CLAUDE_CODE_OAUTH_TOKEN": "x",
        "CLAUDE_CODE_OAUTH_REFRESH_TOKEN": "x",
        "ANTHROPIC_API_KEY": "x",
        "ANTHROPIC_AUTH_TOKEN": "x",
        "ANTHROPIC_BASE_URL": "x",
        "ANTHROPIC_BEDROCK_BASE_URL": "x",
        "ANTHROPIC_CUSTOM_HEADERS": "x",
        "ANTHROPIC_VERTEX_PROJECT_ID": "x",
        "ANTHROPIC_FOUNDRY_API_KEY": "x",
        "AWS_BEARER_TOKEN_BEDROCK": "x",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "AH_CC_TOKEN_worker": "x",
        "AH_ROUTE_API": "1",
        "AH_ROUTE_INTERACTIVE_old": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_GROWTHBOOK": "1",
        "CLAUDE_CONFIG_DIR": "/home/op/.claude",
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": "",
    }
    child = login.child(inherited, tmp_path / "home", "masteratexample_com")
    home = str(tmp_path / "home")
    assert child == {
        "HOME": "/home/op",
        "ANTHROPIC_MODEL": "opus",
        "AGENTIHOOKS_PROFILE_REPORT": "/run/report",
        "AH_ROUTE_INTERACTIVE_masteratexample_com": "1",
        "CLAUDE_CONFIG_DIR": home,
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": home,
    }
    assert login.child({"HOME": "/h"}, tmp_path) == {
        "HOME": "/h",
        "CLAUDE_CONFIG_DIR": str(tmp_path),
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(tmp_path),
    }


def test_the_first_owner_takes_epoch_one_and_each_claim_takes_the_next(ah: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(login, "start_time", lambda pid: None)
    assert login.claim("master@a-1", 10, lambda pid: False) == 1
    assert login.claim("master@a-1", 11, lambda pid: False) == 2
    owner = login.root() / login.OWNER
    assert json.loads(owner.read_text()) == {"holders": {"master@a-1": 11}, "epoch": 2}
    assert owner.stat().st_mode & 0o777 == 0o600
    assert login.root().stat().st_mode & 0o777 == 0o700


def test_a_live_holder_fences_only_another_process_under_its_own_name(ah):
    login.claim("master@a-1", 10, lambda pid: True)
    with pytest.raises(login.LoginRefused, match="^the master login is held by master@a-1, still running$"):
        login.claim("master@a-1", 20, lambda pid: pid == 10)
    assert login.claim("master@a-2", 20, lambda pid: True) == 2
    assert login.claim("master@a-1", 10, lambda pid: True) == 3
    assert login.claim("master@a-3", 30, lambda pid: pid == 20) == 4
    holders = json.loads((login.root() / login.OWNER).read_text())["holders"]
    assert holders == {"master@a-2": 20, "master@a-3": 30}


def test_a_claim_starts_above_the_epoch_another_host_stored(ah):
    assert login.claim("master@a-1", 10, lambda pid: False, floor=7) == 8
    assert login.claim("master@a-1", 10, lambda pid: False, floor=3) == 9


def test_a_process_is_alive_only_by_its_integer_pid():
    assert login._alive(os.getpid()) is True
    assert login._alive(str(os.getpid())) is False
    assert login._alive(None) is False
    assert login._alive(2**22 + 7) is False


class _Stdout:
    def __init__(self):
        self.text, self.flushed = "", ""

    def write(self, text):
        self.text += text

    def flush(self):
        self.flushed = self.text


class FakeBao:
    def __init__(self, stored=None):
        self.stored = dict(stored or {})
        self.writes = []

    def kept(self, bao, path):
        return self.stored if (bao, path) == ("bao", "agentihooks/master-claude-login") else {}

    def update(self, bao, path, change):
        entries = dict(change(dict(self.kept(bao, path))))
        if entries and bao == "bao":
            self.writes.append((path, entries))
        return len(entries)

    def install(self, monkeypatch):
        monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (self.kept(bao, path), 3))
        monkeypatch.setattr(openbao_kv, "update", self.update)
        return self


def _home(tmp_path, grant=GRANT):
    target = tmp_path / "home"
    target.mkdir()
    (target / login.CONFIG).write_text("{}")
    _login(target, grant=grant)
    return target


def test_publish_stores_only_the_native_grant_and_account_with_its_epoch(tmp_path, monkeypatch):
    bao = FakeBao().install(monkeypatch)
    assert login.publish("bao", _home(tmp_path), 4) is True
    assert bao.writes == [
        (
            "agentihooks/master-claude-login",
            {
                "grant": json.dumps(GRANT),
                "account": json.dumps(MASTER_ACCOUNT),
                "epoch": "4",
                "generation": "2000",
                "renewer": login.machine(),
            },
        )
    ]


@pytest.mark.parametrize(("epoch", "expires"), [("1", 2000), ("4", 2000), ("4", 3000)])
def test_publish_never_replaces_a_newer_or_equal_copy(tmp_path, monkeypatch, epoch, expires):
    bao = FakeBao({"grant": json.dumps({**GRANT, "expiresAt": expires}), "epoch": epoch}).install(monkeypatch)
    assert login.publish("bao", _home(tmp_path), 4) is False
    assert bao.writes == []


def test_publish_replaces_an_older_generation_of_the_same_epoch(tmp_path, monkeypatch):
    bao = FakeBao({"epoch": "4", "generation": "1999"}).install(monkeypatch)
    assert login.publish("bao", _home(tmp_path), 4) is True
    assert len(bao.writes) == 1


def test_publish_reads_missing_generations_as_zero(tmp_path, monkeypatch):
    bao = FakeBao({"epoch": "4"}).install(monkeypatch)
    assert login.publish("bao", _home(tmp_path, {"refreshToken": "r", "expiresAt": 1}), 4) is True
    other = tmp_path / "other"
    other.mkdir()
    bao.stored = {}
    assert login.publish("bao", _home(other, {"refreshToken": "r"}), 1) is True
    assert [entries["generation"] for _, entries in bao.writes] == ["1", "0"]


def test_publish_reads_a_missing_stored_epoch_as_zero(tmp_path, monkeypatch):
    bao = FakeBao({"generation": "3000"}).install(monkeypatch)
    assert login.publish("bao", _home(tmp_path), 1) is True
    assert len(bao.writes) == 1


def test_publish_skips_a_home_without_a_refresh_token(tmp_path, monkeypatch):
    bao = FakeBao().install(monkeypatch)
    assert login.publish("bao", _home(tmp_path, {"accessToken": "a"}), 1) is False
    assert bao.writes == []


def test_restore_writes_the_stored_grant_into_a_home_without_one(tmp_path):
    target = tmp_path / "home"
    target.mkdir()
    (target / login.CONFIG).write_text('{"mcpServers": {}}')
    copy = {"grant": json.dumps(GRANT), "account": json.dumps(MASTER_ACCOUNT)}
    assert login.restore(copy, target) is True
    assert json.loads((target / login.CREDENTIALS).read_text()) == {login.GRANT: KEYLESS}
    assert (target / login.CREDENTIALS).stat().st_mode & 0o777 == 0o600
    assert json.loads((target / login.CONFIG).read_text()) == {"mcpServers": {}, login.ACCOUNT: MASTER_ACCOUNT}


def test_restore_keeps_a_live_login_and_skips_an_empty_copy(tmp_path):
    target = _home(tmp_path)
    assert login.restore({"grant": json.dumps({"accessToken": "old"}), "account": "{}"}, target) is False
    assert json.loads((target / login.CREDENTIALS).read_text()) == {login.GRANT: GRANT}
    empty = tmp_path / "empty"
    empty.mkdir()
    assert login.restore({}, empty) is False
    assert not (empty / login.CREDENTIALS).exists()


def test_restore_replaces_a_stale_local_grant_with_a_newer_stored_copy(tmp_path):
    target = _home(tmp_path)
    fresh = {**GRANT, "accessToken": "fresh", "expiresAt": 3000}
    copy = {"grant": json.dumps(fresh), "account": json.dumps(MASTER_ACCOUNT), "generation": "3000"}
    assert login.restore(copy, target) is True
    assert json.loads((target / login.CREDENTIALS).read_text()) == {
        login.GRANT: {"accessToken": "fresh", "expiresAt": 3000}
    }
    older = {"grant": json.dumps({**GRANT, "accessToken": "older"}), "account": "{}", "generation": "1000"}
    assert login.restore(older, target) is False
    assert login.restore(older, target, force=True) is False
    assert json.loads((target / login.CREDENTIALS).read_text())[login.GRANT]["accessToken"] == "fresh"


def test_restore_skips_an_identical_copy_and_one_no_newer_than_the_local_grant(tmp_path):
    target = _home(tmp_path, KEYLESS)
    same = {"grant": json.dumps(GRANT), "account": json.dumps(MASTER_ACCOUNT), "generation": "9999"}
    assert login.restore(same, target, force=True) is False
    equal = {"grant": json.dumps({**GRANT, "accessToken": "other"}), "account": "{}", "generation": "2000"}
    assert login.restore(equal, target) is False
    assert json.loads((target / login.CREDENTIALS).read_text()) == {login.GRANT: KEYLESS}


def test_recover_restores_the_slot_that_owns_the_target(ah, monkeypatch):
    target = login.home(2)
    target.mkdir(parents=True)
    (target / login.CONFIG).write_text("{}")
    _login(target)
    fresh = {**GRANT, "accessToken": "fresh", "expiresAt": 3000}
    copy = {"grant": json.dumps(fresh), "account": json.dumps(MASTER_ACCOUNT), "generation": "3000"}
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao")
    monkeypatch.setattr(login, "stored", lambda bao, number=None: copy if (bao, number) == ("bao", 2) else {})
    assert login.recover(target, {}) is True
    assert json.loads((target / login.CREDENTIALS).read_text()) == {
        login.GRANT: {"accessToken": "fresh", "expiresAt": 3000}
    }


def _slot_home(grant=GRANT):
    target = login.home()
    target.mkdir(parents=True)
    (target / login.CONFIG).write_text("{}")
    _login(target, grant=grant)
    return target


def test_checked_retries_the_native_check_against_the_recovered_target(ah, monkeypatch):
    from scripts.routing import native_login

    target = _slot_home()
    seen = []

    def check(environ, account):
        seen.append((environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"], account))
        if len(seen) == 1:
            raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(login, "recover", lambda found, environ: True)
    assert login.checked(target, {}, "masteratexample_com") is True
    assert seen == [(str(target), "masteratexample_com")] * 2


def test_restore_reads_a_missing_expiry_and_generation_as_zero(tmp_path):
    target = _home(tmp_path, grant={"accessToken": "no expiry"})
    newer = {"grant": json.dumps(GRANT), "account": json.dumps(MASTER_ACCOUNT), "generation": "1"}
    assert login.restore(newer, target) is True
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {**GRANT, "expiresAt": 0}}))
    unnumbered = {"grant": json.dumps({"accessToken": "other", "refreshToken": "refresh"}), "account": "{}"}
    assert login.restore(unnumbered, target) is False


def test_recover_refuses_a_home_outside_every_slot(ah, tmp_path):
    assert login.recover(tmp_path / "elsewhere", {}) is False


def test_checked_fails_when_the_recovered_login_is_still_refused(ah, monkeypatch):
    from scripts.routing import native_login

    def check(environ, account):
        raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(login, "recover", lambda found, environ: True)
    assert login.checked(_slot_home(), {}, "masteratexample_com") is False


@pytest.mark.parametrize("recovered", [True, False])
def test_checked_refuses_a_signed_in_login_the_provider_revoked(ah, monkeypatch, recovered):
    from scripts.routing import native_login

    target = _slot_home()
    probed = []
    monkeypatch.setattr(native_login, "check", lambda environ, account: dict(native_login.PROOF))

    def rejected(environ, account):
        probed.append((environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"], account))
        return True

    monkeypatch.setattr(native_login, "rejected", rejected)
    monkeypatch.setattr(login, "recover", lambda found, environ: recovered)
    assert login.checked(target, {}, "masteratexample_com") is False
    assert probed == [(str(target), "masteratexample_com")] * (2 if recovered else 1)


def test_checked_passes_a_login_the_recovered_copy_restored(ah, monkeypatch):
    from scripts.routing import native_login

    target = _slot_home()
    answers = iter([True, False])
    monkeypatch.setattr(native_login, "check", lambda environ, account: dict(native_login.PROOF))
    monkeypatch.setattr(native_login, "rejected", lambda environ, account: next(answers))
    monkeypatch.setattr(login, "recover", lambda found, environ: True)
    assert login.checked(target, {}, "masteratexample_com") is True


def test_a_revoked_master_login_refuses_the_launch(ah, rendered, tmp_path, monkeypatch):
    from scripts import master_login_chain as chain
    from scripts.routing import native_login
    from scripts.swarm import operator_email

    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(native_login, "check", lambda environ, account: dict(native_login.PROOF))
    monkeypatch.setattr(native_login, "rejected", lambda environ, account: True)
    monkeypatch.setattr(chain, "authorize", lambda *_: "failure", raising=False)
    monkeypatch.setattr(operator_email, "send", lambda *_: "")
    assert _refused(_environ(rendered), tmp_path) == f"{native_login.EXPIRED}; the browser login ended in failure"
    records = (login._alert_folder(_environ(rendered)) / "login-notifications.jsonl").read_text()
    assert [json.loads(line)["step"] for line in records.splitlines()] == ["refusal"]


def test_stored_reads_the_swarm_copy_and_reports_an_outage(monkeypatch, capsys):
    FakeBao({"epoch": "3"}).install(monkeypatch)
    assert login.stored("bao") == {"epoch": "3"}
    assert login.stored(None) == {}

    def down(bao, path):
        raise openbao_kv.OpenBaoError(0, "refused")

    monkeypatch.setattr(openbao_kv, "read", down)
    assert login.stored("bao") == {}
    assert capsys.readouterr().err == "master login recovery copy not read: OpenBao request failed: refused\n"


def test_keep_publishes_and_reports_a_failed_write(tmp_path, monkeypatch, capsys):
    bao = FakeBao().install(monkeypatch)
    target = _home(tmp_path)
    assert login.keep(None, target, 1) is False
    assert login.keep("bao", target, 1) is True
    assert [path for path, _ in bao.writes] == ["agentihooks/master-claude-login"]

    def sealed(*_):
        raise openbao_kv.OpenBaoError(503, "sealed")

    monkeypatch.setattr(openbao_kv, "update", sealed)
    assert login.keep("bao", target, 2) is False
    assert capsys.readouterr().err == "master login recovery copy not stored: OpenBao HTTP 503: sealed\n"


def test_a_checkpoint_publishes_only_from_the_master_login_home(ah, rendered, monkeypatch):
    kept = []
    monkeypatch.setattr(login, "keep", lambda bao, target, epoch, number: kept.append((bao, target, epoch)) or True)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao" if environ.get("OPENBAO_URL") else None)
    monkeypatch.setattr(login, "stored", lambda bao, number=None: {})
    _seed(rendered)
    master = {"OPENBAO_URL": "u", STORE: str(login.home())}
    assert login.checkpoint(master) is True
    login.claim("master@a-1", 10, lambda pid: False)
    assert login.checkpoint({"OPENBAO_URL": "u", STORE: str(rendered)}) is False
    assert login.checkpoint({"OPENBAO_URL": "u"}) is False
    assert login.checkpoint(master) is True
    assert kept == [("bao", login.home(), 0), ("bao", login.home(), 1)]


def _environ(rendered, **extra):
    return {
        "AGENTIHOOKS_SWARM": "rig",
        "AGENTIHOOKS_AGENT_NAME": "master@a-1",
        "CLAUDE_CONFIG_DIR": str(rendered),
        "AH_CC_TOKEN_workeratexample_com": "x",
        **extra,
    }


def _seed(rendered):
    _login(login.build(rendered))


def test_prepare_claims_above_the_stored_epoch_builds_restores_and_keeps(ah, rendered, tmp_path, monkeypatch):
    _seed(rendered)
    calls = []
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao" if environ.get("OPENBAO_URL") else None)
    monkeypatch.setattr(login, "stored", lambda bao, number=None: {"epoch": "5"} if bao == "bao" else {})
    monkeypatch.setattr(login, "restore", lambda copy, target: calls.append(("restore", copy, target)))
    monkeypatch.setattr(login, "keep", lambda bao, target, epoch, number: calls.append(("keep", bao, target, epoch)))
    environ = _environ(rendered, OPENBAO_URL="u")
    target, found = login.prepare(environ, tmp_path)
    assert (target, found) == (login.home(), "masteratexample_com")
    assert calls == [
        ("restore", {"epoch": "5"}, target),
        ("keep", "bao", target, 6),
    ]
    owner = json.loads((login.root() / login.OWNER).read_text())
    assert owner["holders"] == {"master@a-1": os.getpid()}
    calls.clear()
    login.prepare(_environ(rendered), tmp_path)
    assert calls == [("restore", {}, target), ("keep", None, target, 7)]


def test_prepare_without_a_stored_epoch_takes_epoch_one(ah, rendered, tmp_path, monkeypatch):
    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao")
    monkeypatch.setattr(login, "stored", lambda bao, number=None: {})
    monkeypatch.setattr(login, "keep", lambda *_: True)
    login.prepare(_environ(rendered), tmp_path)
    assert json.loads((login.root() / login.OWNER).read_text())["epoch"] == 1


def test_prepare_skips_the_primary_login_at_its_reserve(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_logins

    _seed(rendered)
    monkeypatch.setenv(login.ORDER_ENV, "master@example.com")
    monkeypatch.setattr(master_logins, "left", lambda account, now: 2.0)
    with pytest.raises(login.LoginRefused, match="masteratexample_com reserved at 2% of the week left"):
        login.prepare(_environ(rendered), tmp_path)


def test_prepare_refuses_incompatible_settings_before_touching_the_lease_or_home(ah, rendered, tmp_path, monkeypatch):
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: pytest.fail("store read before refusal"))
    _settings(tmp_path / ".claude" / "settings.json", {"apiKeyHelper": "/bin/key"})
    with pytest.raises(login.LoginRefused, match="sets apiKeyHelper$"):
        login.prepare(_environ(rendered), tmp_path)
    assert not login.root().exists()
    _settings(rendered / "settings.json", {"env": {"ANTHROPIC_API_KEY": "x"}})
    with pytest.raises(login.LoginRefused, match="sets ANTHROPIC_API_KEY$"):
        login.prepare(_environ(rendered), tmp_path / "elsewhere")


def test_refusal_reads_the_managed_settings_by_default(tmp_path, monkeypatch):
    managed = tmp_path / "managed.json"
    _settings(managed, {"apiKeyHelper": "/bin/key"})
    monkeypatch.setattr(login, "MANAGED", managed)
    assert login.refusal(tmp_path / "home", tmp_path) == f"{managed} sets apiKeyHelper"


def test_launch_execs_native_claude_in_the_private_home_with_the_session_setting(
    ah, rendered, tmp_path, monkeypatch, capsys
):
    from scripts import install
    from scripts.routing import native_login

    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.chdir(tmp_path)
    executed, out = [], _Stdout()
    monkeypatch.setattr(
        login.os, "execvpe", lambda binary, argv, env: executed.append((binary, argv, env, out.flushed))
    )
    monkeypatch.setattr(login.sys, "stdout", out)
    report = tmp_path / "route"
    login.launch_claude(
        "/opt/claude", ["--model", "opus"], _environ(rendered, CLAUDE_CODE_OAUTH_TOKEN="x"), str(report)
    )
    binary, argv, env, flushed = executed[0]
    assert flushed == "[agenti] account=masteratexample_com route=master-login\n"
    assert binary == "/opt/claude"
    assert argv == install._claude_command(
        "/opt/claude", ["--settings", '{"forceLoginMethod":"claudeai"}', "--model", "opus"]
    )
    assert env["CLAUDE_CONFIG_DIR"] == str(_folder(ah))
    assert env["CLAUDE_SECURESTORAGE_CONFIG_DIR"] == str(login.home())
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env and "AH_CC_TOKEN_workeratexample_com" not in env
    assert env["AH_ROUTE_INTERACTIVE_masteratexample_com"] == "1"
    assert report.read_text().splitlines() == ["status=routed", "account=masteratexample_com", "placement=forced"]


def test_launch_turns_a_refusal_into_a_routing_error(ah, rendered, tmp_path, monkeypatch):
    from scripts.claude_quota_balancer import RoutingError

    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    (rendered / "settings.json").write_text('{"apiKeyHelper":"unsafe"}')
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RoutingError, match="sets apiKeyHelper$"):
        login.launch_claude("/opt/claude", [], _environ(rendered), "")


@pytest.mark.feature("master-login-launch-folder-trust")
def test_a_master_launch_into_a_new_folder_trusts_it_in_a_shared_login_home(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.routing import native_login

    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    _seed(rendered)
    login._write(login.root() / login.OWNER, {"epoch": 3, "holders": {"master@a-0": os.getppid()}})
    scratch = tmp_path / "scratch"
    (scratch / ".git").mkdir(parents=True)
    assert "projects" not in json.loads((login.home() / login.CONFIG).read_text())
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.chdir(scratch)
    executed = []
    monkeypatch.setattr(login.os, "execvpe", lambda binary, argv, env: executed.append(env))
    login.launch_claude("/opt/claude", [], _environ(rendered), "")
    linked = _folder(ah)
    assert executed[0]["CLAUDE_CONFIG_DIR"] == str(linked)
    projects = json.loads((linked / login.CONFIG).read_text())["projects"]
    assert projects[str(scratch.resolve())] == {"hasTrustDialogAccepted": True}
    assert capsys.readouterr().err == ""


@pytest.mark.feature("master-login-launch-folder-trust")
def test_a_master_launch_with_folder_trust_off_reports_the_wait_and_marks_nothing(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.claude_trust import WAIT_NOTICE
    from scripts.routing import native_login

    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    _seed(rendered)
    scratch = tmp_path / "scratch"
    (scratch / ".git").mkdir(parents=True)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.chdir(scratch)
    executed = []
    monkeypatch.setattr(login.os, "execvpe", lambda binary, argv, env: executed.append(env))
    login.launch_claude("/opt/claude", [], _environ(rendered, AGENTIHOOKS_TRUST_LAUNCH_DIR="0"), "")
    assert len(executed) == 1
    assert "projects" not in json.loads((login.home() / login.CONFIG).read_text())
    assert capsys.readouterr().err == (
        f"[agenti] Claude does not trust {scratch.resolve()} (AGENTIHOOKS_TRUST_LAUNCH_DIR is off); {WAIT_NOTICE}\n"
    )


def test_the_claude_launcher_hands_the_master_login_route_to_this_module(tmp_path, monkeypatch):
    import fcntl

    from scripts import install

    seen = []
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr("scripts.deps_preflight.ensure", lambda: None)
    monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda _: tmp_path / "quota.json")
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/opt/{name}")

    def launch(*args):
        with (tmp_path / "claude-route.lock").open("a+") as waiting:
            fcntl.flock(waiting, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(args)

    monkeypatch.setattr(login, "launch_claude", launch)
    install.cmd_claude(["--route", "master-login", "--agentihooks-report", str(tmp_path / "r"), "--version"])
    assert seen == [("/opt/claude", ["--version"], install.os.environ, str(tmp_path / "r"))]


def test_the_stop_hook_checkpoints_the_master_login_and_logs_a_failure(monkeypatch):
    from hooks import hook_manager

    seen, logged = [], []
    monkeypatch.setattr(login, "checkpoint", lambda environ: seen.append(environ))
    monkeypatch.setattr(hook_manager, "log", lambda message, data: logged.append((message, data)))
    hook_manager._master_login_checkpoint()
    assert seen == [os.environ] and logged == []

    def broken(environ):
        raise OSError("disk full")

    monkeypatch.setattr(login, "checkpoint", broken)
    hook_manager._master_login_checkpoint()
    assert logged == [("master login checkpoint failed", {"error": "disk full"})]


def test_a_worker_token_master_launch_holds_its_workers_at_the_one_master_ceiling(
    ah: object, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.claude_quota_balancer import ClaudeTokenSource, ProbeResult, QuotaWindow
    from scripts.routing import native_login

    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    _seed(rendered)
    store = _store(tmp_path)
    monkeypatch.setattr(login, "routing_store", lambda environ: store)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.chdir(tmp_path)
    executed = []
    monkeypatch.setattr(login.os, "execvpe", lambda binary, argv, env: executed.append(env))
    environ = _environ(rendered, AH_CC_TOKEN_masteratexample_com="x")
    report = tmp_path / "route"
    login.launch_claude("/opt/claude", [], environ, str(report))
    assert report.read_text().splitlines() == ["status=routed", "account=masteratexample_com", "placement=forced"]
    env = executed[0]
    assert not any(name.startswith("AH_CC_TOKEN_") for name in env)
    monkeypatch.setattr(master_account, "load_logins", lambda seen: master_account.logins(store, seen))
    source = ClaudeTokenSource(gate=reservation.slot_gate("claude", environ))

    def week(used: float, account: str = "masteratexample_com") -> ProbeResult:
        return ProbeResult(account, "allowed", "NORMAL", 90, QuotaWindow(10), QuotaWindow(used))

    assert source.cap(week(30.0), 0) == 0
    assert source.cap(week(29.0), 0) > 0
    assert source.cap(week(30.0, "workeratexample_com"), 0) > 0


def test_slot_one_keeps_the_original_home_and_record(ah, monkeypatch):
    monkeypatch.delenv(login.SLOT_ENV, raising=False)
    assert login.slot() == 1
    assert login.root() == ah / "master-login"
    assert login.creds() == login.CREDS


def test_the_active_slot_file_picks_the_home_and_record(ah, monkeypatch):
    monkeypatch.delenv(login.SLOT_ENV, raising=False)
    login.use(4)
    assert login.root() == ah / "master-login-4"
    assert login.creds() == f"{login.CREDS}-4"


def test_an_unreadable_or_out_of_range_slot_falls_back_to_slot_one(ah, monkeypatch):
    monkeypatch.setenv(login.SLOT_ENV, "nine")
    assert login.slot() == 1
    monkeypatch.setenv(login.SLOT_ENV, str(login.MAX_SLOTS + 1))
    assert login.slot() == 1


def test_use_refuses_a_slot_outside_the_cap(ah):
    with pytest.raises(login.LoginRefused):
        login.use(0)


@pytest.mark.parametrize("number", [0, login.MAX_SLOTS + 1])
def test_use_names_the_refused_slot_and_the_cap(ah, number):
    with pytest.raises(login.LoginRefused) as refused:
        login.use(number)
    assert str(refused.value) == f"master login slot {number} is outside 1 to {login.MAX_SLOTS}"
    assert not (ah / login.SLOT_FILE).exists()


@pytest.mark.parametrize("number", [1, login.MAX_SLOTS])
def test_use_and_slot_accept_the_first_and_last_slot(ah, monkeypatch, number):
    monkeypatch.delenv(login.SLOT_ENV, raising=False)
    login.use(number)
    assert (ah / login.SLOT_FILE).read_text() == f"{number}\n"
    assert login.slot() == number
    monkeypatch.setenv(login.SLOT_ENV, str(number))
    assert login.slot() == number


def test_slot_zero_falls_back_to_slot_one(ah, monkeypatch):
    monkeypatch.setenv(login.SLOT_ENV, "0")
    assert login.slot() == 1


def test_use_creates_a_nested_missing_home(tmp_path, monkeypatch):
    nested = tmp_path / "a" / "b" / "ah"
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", nested)
    monkeypatch.delenv(login.SLOT_ENV, raising=False)
    login.use(2)
    assert (nested / login.SLOT_FILE).read_text() == "2\n"


def test_a_slot_takeover_records_the_login_time(tmp_path, monkeypatch):
    monkeypatch.setenv(login.SLOT_ENV, "2")
    monkeypatch.setattr(login, "time", SimpleNamespace(time=lambda: 1234.5))
    target, store = _home(tmp_path), _store(tmp_path)
    environ = {"AH_CC_TOKEN_masteratexample_com": "x", "AH_CC_TOKEN_other": "y", "AGENTIHOOKS_AGENT_NAME": "m"}
    store.set("master-account-claude-2", "other", "operator", 1.0)
    assert login.account(target, environ, _given(store, environ)) == "masteratexample_com"
    written = [entry for entry in store.history() if entry["key"] == "master-account-claude-2"]
    assert (written[-1]["value"], written[-1]["actor"], written[-1]["at"]) == ("masteratexample_com", "m", 1234.5)


@pytest.mark.parametrize(
    "valid,outcome", [(True, "failure"), (False, "success"), (False, "captcha"), (False, "failure")]
)
def test_launch_preparation_checks_live_login_then_waits_for_browser(
    ah, rendered, tmp_path, monkeypatch, valid, outcome
):
    from scripts import master_login_chain as chain
    from scripts.routing import native_login
    from scripts.swarm import operator_email

    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    calls = []

    def check(environ, account):
        calls.append("current")
        assert account == "masteratexample_com"
        assert environ["CLAUDE_CONFIG_DIR"] == str(_folder(ah))
        assert environ[STORE] == str(login.home())
        if not valid and calls.count("current") == 1:
            raise native_login.LoginError(native_login.EXPIRED)
        return dict(native_login.PROOF)

    def browser(environ, target):
        calls.append("browser")
        assert environ == _environ(rendered)
        assert target == login.home()
        return outcome

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(chain, "authorize", browser, raising=False)
    sent = []
    monkeypatch.setattr(operator_email, "send", lambda *args: sent.append(args) or "")
    environ = _environ(rendered)
    usable = valid or outcome == "success"
    prepared = login.prepare_launch(environ, tmp_path) if usable else _refused(environ, tmp_path)
    records = [
        json.loads(line) for line in (login.home().parent / "login-notifications.jsonl").read_text().splitlines()
    ]
    if usable:
        assert prepared == (login.home(), "masteratexample_com")
        assert calls == (["current"] if valid else ["current", "browser", "current"])
        assert sent == []
        assert all(record["transport"] != "email" for record in records)
    else:
        assert prepared == f"{native_login.EXPIRED}; the browser login ended in {outcome}"
        assert calls == ["current", "browser"]
        assert login.holders(login.root()) == {}
        assert sent == [
            (
                "Master did not start without a claude.ai login",
                "master@a-1 did not start: no stored claude.ai login is usable and the browser authorization ended in "
                f"{outcome}. Sign in again with agentihooks claude login --master.",
                _environ(rendered),
                str(tmp_path),
            )
        ]
        token_records = (login._alert_folder(_environ(rendered)) / "login-notifications.jsonl").read_text()
        assert [json.loads(line) for line in token_records.splitlines()] == [
            {"step": "refusal", "outcome": outcome, "transport": "email", "agent": "master@a-1"}
        ]


def test_launch_preparation_reports_a_refused_operator_email(ah, rendered, tmp_path, monkeypatch, capsys):
    from scripts import master_login_chain as chain
    from scripts.routing import native_login
    from scripts.swarm import operator_email

    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)

    def check(environ, account):
        raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(chain, "authorize", lambda *_: "captcha", raising=False)
    monkeypatch.setattr(operator_email, "send", lambda *_: "email failed: down")
    assert "ended in captcha" in _refused(_environ(rendered), tmp_path)
    assert capsys.readouterr().err == "[agenti] operator login email refused: email failed: down\n"
    token_records = (login._alert_folder(_environ(rendered)) / "login-notifications.jsonl").read_text()
    assert [json.loads(line) for line in token_records.splitlines()] == [
        {
            "step": "refusal",
            "outcome": "captcha",
            "transport": "refused",
            "agent": "master@a-1",
            "reason": "email failed: down",
        }
    ]


def test_a_refused_launch_sends_once_through_the_gateway_notifications_tool(ah, rendered, tmp_path, monkeypatch):
    from hooks.integrations.mailer import EmailClient
    from scripts import master_login_chain as chain
    from scripts.routing import native_login
    from scripts.swarm import operator_email

    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)

    def check(environ, account):
        raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(chain, "authorize", lambda *_: "failure")
    monkeypatch.setattr(EmailClient, "reachable", lambda self, timeout=3.0: False)
    sent = []
    monkeypatch.setattr(operator_email, "gateway_send", lambda *args: sent.append(args) or {"status": "sent"})
    environ = {
        **_environ(rendered),
        "AGENTIHOOKS_OPERATOR_EMAIL": "op@example.com",
        "MCP_KEY_GATEWAY": "k",
        "LANGFUSE_MCP_URL": "https://gw/mcp/",
    }
    assert "ended in failure" in _refused(environ, tmp_path)
    assert [(url, key, arguments["to"], arguments["subject"]) for url, key, arguments in sent] == [
        ("https://gw/mcp/", "k", "op@example.com", "Master did not start without a claude.ai login")
    ]
    token_records = (login._alert_folder(environ) / "login-notifications.jsonl").read_text()
    assert [json.loads(line)["transport"] for line in token_records.splitlines()] == ["email"]


def test_launch_preparation_recovers_the_stored_login_before_any_browser_step(ah, rendered, tmp_path, monkeypatch):
    from scripts import master_login_chain as chain
    from scripts.routing import native_login

    _seed(rendered)
    fresh = {**GRANT, "accessToken": "fresh", "expiresAt": 3000}
    copy = {"grant": json.dumps(fresh), "account": json.dumps(MASTER_ACCOUNT), "generation": "3000"}
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao")
    monkeypatch.setattr(login, "stored", lambda bao, number=None: copy if (bao, number) == ("bao", 1) else {})
    monkeypatch.setattr(login, "keep", lambda *_: False)
    calls = []

    def check(environ, account):
        grant = json.loads((login.home() / login.CREDENTIALS).read_text())[login.GRANT]
        calls.append(grant["accessToken"])
        if grant != {"accessToken": "fresh", "expiresAt": 3000}:
            raise native_login.LoginError(native_login.EXPIRED)
        return dict(native_login.PROOF)

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(chain, "authorize", lambda *_: calls.append("browser") or "failure", raising=False)
    assert login.prepare_launch(_environ(rendered), tmp_path) == (login.home(), "masteratexample_com")
    assert calls == ["fresh"]


def test_launch_preparation_emails_once_when_no_slot_can_take_the_browser(ah, rendered, tmp_path, monkeypatch):
    from scripts import master_login_chain as chain
    from scripts.swarm import operator_email

    def refused(*_):
        raise login.LoginRefused(login.NO_LOGIN)

    def held(*_):
        raise login.LoginRefused("every stored master claude ai login is held")

    sent = []
    monkeypatch.setattr(login, "prepare", refused)
    monkeypatch.setattr(login, "browser_home", held)
    monkeypatch.setattr(chain, "authorize", lambda *_: pytest.fail("no slot means no browser request"))
    monkeypatch.setattr(operator_email, "send", lambda *args: sent.append(args) or "")
    from unittest.mock import Mock, call

    alerted = Mock(wraps=chain.alert)
    monkeypatch.setattr(chain, "alert", alerted)
    env = _environ(rendered)
    for _ in range(2):
        assert _refused(env, tmp_path) == f"{login.NO_LOGIN}; the browser login ended in failure"
    assert alerted.call_args_list == [call(env, login._alert_folder(env) / "claude", "failure", str(tmp_path))] * 2
    assert sent == [
        (
            "Master did not start without a claude.ai login",
            "master@a-1 did not start: no stored claude.ai login is usable and the browser authorization ended in "
            "failure. Sign in again with agentihooks claude login --master.",
            env,
            str(tmp_path),
        )
    ]
    folder = login._alert_folder(env)
    assert folder.parent == ah / "master-token"
    assert folder.stat().st_mode & 0o777 == 0o700
    assert [json.loads(line) for line in (folder / "login-notifications.jsonl").read_text().splitlines()] == [
        {"step": "refusal", "outcome": "failure", "transport": "email", "agent": "master@a-1"}
    ]


def test_browser_preparation_skips_a_slot_held_by_another_process(ah, rendered, tmp_path, monkeypatch):
    from scripts import master_login_chain as chain
    from scripts.routing import native_login

    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    login.root(1).mkdir(parents=True)
    login._write(login.root(1) / login.OWNER, {"epoch": 4, "holders": {"other": os.getppid()}})
    observed = []

    def browser(environ, target):
        observed.append(target)
        _login(target)
        return "success"

    monkeypatch.setattr(chain, "authorize", browser, raising=False)
    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    assert login.prepare_launch(_environ(rendered), tmp_path) == (login.home(2), "masteratexample_com")
    assert observed == [login.home(2)]
    assert login.holders(login.root(1)) == {"other": os.getppid()}
    assert login.holders(login.root(2)) == {"master@a-1": os.getpid()}


def _spare_slot(rendered: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import master_logins

    _seed(rendered)
    with login._locked(login.root(2)) as folder:
        _login(login._rebuild(folder, rendered / login.CONFIG), account={"emailAddress": "spare@example.com"})
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 0.0, 0.0))
    monkeypatch.setattr(reservation, "primary_reserved", lambda *_: False)


@pytest.mark.feature("operator-master-up-resume-master-login")
@pytest.mark.parametrize(("used", "number"), [(97.9, 1), (98.0, 2), (100.0, 2)])
def test_a_drained_login_cannot_outrank_a_failed_login_with_room(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, used: float, number: int
) -> None:
    from scripts import master_logins

    _spare_slot(rendered, monkeypatch)
    login.mark_failed(2)
    monkeypatch.setattr(
        master_logins, "usage", lambda account, now: (0.0, used if account == "masteratexample_com" else 5.0, now)
    )
    target, found = login.prepare(_environ(rendered), tmp_path)
    assert (target, found) == (login.home(number), "masteratexample_com" if number == 1 else "spareatexample_com")
    assert login.holders(login.root(number)) == {"master@a-1": os.getpid()}
    assert login.holders(login.root(3 - number)) == {}


@pytest.mark.feature("operator-master-up-resume-master-login")
def test_a_single_drained_login_is_not_claimed(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_logins

    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 100.0, now))
    monkeypatch.setattr(reservation, "primary_reserved", lambda *_: False)
    with pytest.raises(login.LoginRefused) as refused:
        login.prepare(_environ(rendered), tmp_path)
    assert str(refused.value) == login.ALL_HELD.format(held="masteratexample_com drained")
    assert login.holders(login.root()) == {}


@pytest.mark.feature("master-login-pick-agrees-with-handoff-week-line")
@pytest.mark.parametrize(("used", "number"), [(96.9, 1), (97.0, 2)])
def test_a_login_at_the_hooks_handoff_week_line_yields_to_a_login_with_room(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, used: float, number: int
) -> None:
    from hooks import config as hooks_config
    from scripts import master_logins

    _spare_slot(rendered, monkeypatch)
    monkeypatch.setattr(hooks_config, "QUOTA_HANDOFF_WEEK_PCT", 97.0)
    monkeypatch.setattr(
        master_logins, "usage", lambda account, now: (0.0, used if account == "masteratexample_com" else 50.0, now)
    )
    target, found = login.prepare(_environ(rendered), tmp_path)
    assert (target, found) == (login.home(number), "masteratexample_com" if number == 1 else "spareatexample_com")
    assert login.holders(login.root(number)) == {"master@a-1": os.getpid()}
    assert login.holders(login.root(3 - number)) == {}


@pytest.mark.feature("master-login-pick-agrees-with-handoff-week-line")
def test_a_preferred_login_at_the_hooks_handoff_week_line_is_tried_after_a_login_with_room(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config as hooks_config
    from scripts import master_logins

    _spare_slot(rendered, monkeypatch)
    monkeypatch.setenv(login.ORDER_ENV, "master@example.com")
    monkeypatch.setattr(hooks_config, "QUOTA_HANDOFF_WEEK_PCT", 97.0)
    monkeypatch.setattr(
        master_logins, "usage", lambda account, now: (0.0, 97.0 if account == "masteratexample_com" else 50.0, now)
    )
    with login._locked(login.root(2)) as folder:
        login._claim(folder, "master@a-1", os.getppid(), lambda _: True, 0)
    with pytest.raises(login.LoginRefused) as refused:
        login.prepare(_environ(rendered), tmp_path)
    assert str(refused.value) == login.ALL_HELD.format(
        held="spareatexample_com by master@a-1; masteratexample_com drained"
    )


@pytest.mark.feature("master-login-limit-recovery")
def test_launch_moves_to_the_next_stored_slot_when_the_taken_login_fails_its_check(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_login_chain as chain
    from scripts.routing import native_login

    _spare_slot(rendered, monkeypatch)
    checked = []

    def check(environ: dict[str, str], account: str) -> dict[str, str]:
        checked.append(account)
        if environ[STORE] == str(login.home(1)):
            raise native_login.LoginError(native_login.EXPIRED)
        return dict(native_login.PROOF)

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(native_login, "rejected", lambda *_: False)
    monkeypatch.setattr(chain, "authorize", lambda *_: pytest.fail("a usable stored slot needs no browser"))
    assert login.prepare_launch(_environ(rendered), tmp_path) == (login.home(2), "spareatexample_com")
    assert (checked[0], checked[-1]) == ("masteratexample_com", "spareatexample_com")
    assert login.holders(login.root(1)) == {}
    assert login.holders(login.root(2)) == {"master@a-1": os.getpid()}
    assert (login.failed(1), login.failed(2)) == (True, False)
    login.release(login.home(2), _environ(rendered))
    checked.clear()
    assert login.prepare_launch(_environ(rendered), tmp_path) == (login.home(2), "spareatexample_com")
    assert checked == ["spareatexample_com"]
    written = (login.home(1) / login.CREDENTIALS).stat().st_mtime + 5
    os.utime(login.home(1) / login.CREDENTIALS, (written, written))
    assert login.failed(1) is False


@pytest.mark.feature("master-login-limit-recovery")
def test_launch_keeps_the_failed_slot_for_the_browser_when_no_other_slot_works(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_login_chain as chain
    from scripts.routing import native_login

    _spare_slot(rendered, monkeypatch)

    def check(environ: dict[str, str], account: str) -> dict[str, str]:
        raise native_login.LoginError(native_login.EXPIRED)

    browsed = []
    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(chain, "authorize", lambda environ, target: browsed.append(target) or "failure")
    monkeypatch.setattr(login, "_alert", lambda *_: None)
    assert _refused(_environ(rendered), tmp_path).startswith(native_login.EXPIRED)
    assert browsed == [login.home(1)]
    assert login.holders(login.root(1)) == {}
    assert login.holders(login.root(2)) == {}
    assert login.failed(2) is True


@pytest.mark.feature("master-login-limit-recovery")
def test_a_slot_marked_from_the_pane_sends_the_relaunch_to_the_next_slot_even_when_its_check_passes(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_login_chain as chain
    from scripts.routing import native_login

    _spare_slot(rendered, monkeypatch)
    login._write(login.root(1) / login.OWNER, {"holders": {"master@old": os.getpid()}, "epoch": 3})
    assert login.mark_held_failed("master@old") == [1]
    assert login.mark_held_failed("master@none") == []
    login._write(login.root(1) / login.OWNER, {"holders": {}, "epoch": 3})
    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    monkeypatch.setattr(native_login, "rejected", lambda *_: False)
    monkeypatch.setattr(chain, "authorize", lambda *_: pytest.fail("a usable stored slot needs no browser"))
    assert login.prepare_launch(_environ(rendered), tmp_path) == (login.home(2), "spareatexample_com")


@pytest.mark.feature("master-login-limit-recovery")
def test_marking_a_slot_failed_records_that_slot_against_its_own_login_write(
    ah: Path, rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spare_slot(rendered, monkeypatch)
    written = (login.home(1) / login.CREDENTIALS).stat().st_mtime + 30
    os.utime(login.home(2) / login.CREDENTIALS, (written, written))
    login._write(login.root(2) / login.OWNER, {"holders": {"master@old": os.getpid()}, "epoch": 3})
    assert login.mark_held_failed("master@old") == [2]
    assert login._read(login.root(2) / login.FAILED) == {"credentials": written}
    assert (login.failed(1), login.failed(2)) == (False, True)
    (login.home(2) / login.CREDENTIALS).unlink()
    login.mark_failed(2)
    assert login._read(login.root(2) / login.FAILED) == {"credentials": 0.0}
    assert login.failed(1) is False
    assert login.spare() is True
    login.mark_failed(1)
    assert login.spare() is False


@pytest.mark.feature("master-login-limit-recovery")
def test_a_spare_slot_is_any_stored_login_not_failed_since_it_was_written(
    ah: Path, rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spare_slot(rendered, monkeypatch)
    login.mark_failed(1)
    assert login.spare() is True
    login.mark_failed(2)
    assert login.spare() is False


@pytest.mark.feature("master-login-limit-recovery")
def test_a_move_from_a_refused_slot_checks_each_other_slot_once_and_marks_both(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.routing import native_login

    _spare_slot(rendered, monkeypatch)
    checked = []

    def check(environ: dict[str, str], account: str) -> dict[str, str]:
        checked.append(account)
        raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(native_login, "rejected", lambda *_: False)
    assert login.move(_environ(rendered), tmp_path, login.home(2)) is None
    assert checked == ["masteratexample_com"]
    assert (login.failed(1), login.failed(2)) == (True, True)
    assert login.holders(login.root(1)) == {}


def test_prepare_launch_keeps_incompatible_settings_away_from_the_browser(ah, rendered, tmp_path, monkeypatch):
    from scripts import master_login_chain as chain

    (rendered / "settings.json").write_text('{"apiKeyHelper":"unsafe"}')
    monkeypatch.setattr(
        chain, "authorize", lambda *_: pytest.fail("settings refusal must precede browser"), raising=False
    )
    with pytest.raises(login.LoginRefused, match="sets apiKeyHelper$"):
        login.prepare_launch(_environ(rendered), tmp_path)
    assert not login.root().exists()


def test_browser_home_refuses_when_all_slots_are_occupied(ah, rendered):
    for number in login.numbers():
        login.root(number).mkdir(parents=True)
        login._write(login.root(number) / login.OWNER, {"holders": {"other": os.getppid()}})
    with pytest.raises(login.LoginRefused, match="^all 5 master login slots hold a login"):
        login.browser_home(_environ(rendered))
    assert all(login.holders(login.root(number)) == {"other": os.getppid()} for number in login.numbers())


def test_release_keeps_other_holders_and_the_owner_epoch(ah, rendered):
    login.root().mkdir(parents=True)
    login._write(
        login.root() / login.OWNER,
        {"epoch": 7, "alone": "master@a-1", "holders": {"master@a-1": os.getpid(), "other": os.getppid()}},
    )
    login.release(login.home(), _environ(rendered))
    assert json.loads((login.root() / login.OWNER).read_text()) == {"epoch": 7, "holders": {"other": os.getppid()}}


def test_release_never_drops_a_successor_with_the_same_name(ah, rendered):
    login.root().mkdir(parents=True)
    login._write(
        login.root() / login.OWNER, {"epoch": 8, "alone": "master@a-1", "holders": {"master@a-1": os.getppid()}}
    )
    login.release(login.home(), _environ(rendered))
    assert json.loads((login.root() / login.OWNER).read_text()) == {
        "epoch": 8,
        "alone": "master@a-1",
        "holders": {"master@a-1": os.getppid()},
    }


def test_prepare_launch_refuses_without_touching_fully_held_logins(ah, rendered, tmp_path, monkeypatch):
    from scripts import master_login_chain as chain
    from scripts import master_logins

    monkeypatch.setattr(master_logins, "left", lambda *_: 100.0)

    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    for number in login.numbers():
        target = (
            login.build(rendered)
            if number == login.slot()
            else login._rebuild(login.root(number), rendered / login.CONFIG)
        )
        _login(target)
        login._write(
            login.root(number) / login.OWNER, {"epoch": 3, "alone": "other", "holders": {"other": os.getppid()}}
        )
    monkeypatch.setattr(chain, "authorize", lambda *_: pytest.fail("there is no free browser slot"), raising=False)
    refusal = _refused(_environ(rendered), tmp_path)
    assert refusal.startswith(login.ALL_HELD_PREFIX)
    assert refusal.endswith("; the browser login ended in failure")
    assert all(login.holders(login.root(number)) == {"other": os.getppid()} for number in login.numbers())


def test_browser_home_preserves_an_existing_unheld_grant(ah, rendered):
    _seed(rendered)
    assert login.browser_home(_environ(rendered)) == login.home(2)
    assert login.login_account(1) == "masteratexample_com"
    held = json.loads((login.root(2) / login.OWNER).read_text())
    assert held == {
        "epoch": 1,
        "alone": "master@a-1",
        "holders": {"master@a-1": os.getpid()},
        "starts": {"master@a-1": start_time(os.getpid())},
    }


def test_native_master_launch_checks_the_session_before_exec(ah, rendered, tmp_path, monkeypatch):
    from scripts.hive import account_slots
    from scripts.routing import native_login

    _seed(rendered)
    checked = []
    monkeypatch.setattr(openbao_kv, "from_env", lambda _: None)
    monkeypatch.setattr(native_login, "check", lambda environ, account: checked.append(account))
    monkeypatch.setattr(account_slots, "execute", lambda harness, account, environ, launch: launch(environ))
    monkeypatch.setattr(login.os, "execvpe", lambda *_: None)
    monkeypatch.chdir(tmp_path)
    login.launch_claude("/opt/claude", ["--model", "opus"], _environ(rendered), "")
    assert checked == ["masteratexample_com"]


def test_browser_success_rechecks_the_same_claimed_slot(ah, rendered, tmp_path, monkeypatch):
    from scripts import master_login_chain as chain
    from scripts import master_logins
    from scripts.routing import native_login

    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda _: None)
    monkeypatch.setattr(master_logins, "left", lambda *_: 100.0)
    checked = []

    def check(environ, account):
        checked.append(environ["CLAUDE_CONFIG_DIR"])
        if len(checked) == 1:
            raise native_login.LoginError(native_login.EXPIRED)
        return dict(native_login.PROOF)

    def browser(environ, target):
        other = login._rebuild(login.root(2), rendered / login.CONFIG)
        _login(other)
        monkeypatch.setenv(login.SLOT_ENV, "2")
        return "success"

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(chain, "authorize", browser)
    assert login.prepare_launch(_environ(rendered), tmp_path) == (login.home(1), "masteratexample_com")
    assert checked == [str(_folder(ah))] * 2
    assert login.holders(login.root(1)) == {"master@a-1": os.getpid()}
    assert login.holders(login.root(2)) == {}


def test_incomplete_account_metadata_renews_the_already_claimed_slot(ah, rendered, tmp_path, monkeypatch):
    from scripts import master_login_chain as chain
    from scripts.routing import native_login

    _seed(rendered)
    login._write(login.home(1) / login.CONFIG, {})
    monkeypatch.setattr(openbao_kv, "from_env", lambda _: None)
    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    seen = []

    def browser(environ, target):
        seen.append(target)
        _login(target)
        return "success"

    monkeypatch.setattr(chain, "authorize", browser)
    assert login.prepare_launch(_environ(rendered), tmp_path) == (login.home(1), "masteratexample_com")
    assert seen == [login.home(1)]
    assert login.holders(login.root(1)) == {"master@a-1": os.getpid()}
    assert login.holders(login.root(2)) == {}


def test_browser_renewal_keeps_the_slot_epoch_report_and_audit(ah, rendered, tmp_path, monkeypatch):
    from unittest.mock import Mock, call

    from scripts import master_login_chain as chain
    from scripts.routing import native_login

    monkeypatch.setenv(login.SLOT_ENV, "2")
    _seed(rendered)
    target = login.home(2)
    linked = _folder(ah)
    report = tmp_path / "binding.json"
    report.write_text(json.dumps({"state": "pending"}))
    env = _environ(rendered, **{binding.REPORT: str(report)})
    bao = object()
    from_env = Mock(return_value=bao)
    keep = Mock()
    rehome = Mock()
    checked_account = Mock(wraps=login.account)
    monkeypatch.setattr(openbao_kv, "from_env", from_env)
    monkeypatch.setattr(login, "stored", lambda *_: {})
    monkeypatch.setattr(login, "keep", keep)
    monkeypatch.setattr(login, "account", checked_account)
    monkeypatch.setattr(binding, "rehome", rehome)
    checks = []

    def check(child, account):
        checks.append((child["CLAUDE_CONFIG_DIR"], account))
        if len(checks) == 1:
            raise native_login.LoginError(native_login.EXPIRED)

    def browser(environ, found):
        assert environ is env and found == target
        monkeypatch.setenv(login.SLOT_ENV, "1")
        return "success"

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(chain, "authorize", browser)
    assert login.prepare_launch(env, tmp_path) == (target, "masteratexample_com")
    assert checks == [(str(linked), "masteratexample_com")] * 2
    assert from_env.call_args_list == [call(env)] * 4
    assert login.failed(2) is True
    assert checked_account.call_args_list == [call(target, env, number=2)] * 2
    assert keep.call_args_list == [call(bao, target, 1, 2)] * 2
    assert rehome.call_args_list == [call(report, linked)] * 2
    assert [json.loads(line) for line in (target.parent / "login-notifications.jsonl").read_text().splitlines()] == [
        {"step": "current", "outcome": "unavailable", "transport": "none"},
        {"step": "current", "outcome": "success", "transport": "none"},
    ]


def test_claimed_home_finds_only_this_process_in_a_non_default_slot(ah, rendered):
    name = _environ(rendered)["AGENTIHOOKS_AGENT_NAME"]
    for number, pid in [(1, os.getppid()), (2, os.getpid())]:
        login.root(number).mkdir(parents=True)
        login._write(login.root(number) / login.OWNER, {"holders": {name: pid}})
    assert login.claimed_home(_environ(rendered)) == login.home(2)


def test_browser_home_reclaims_a_dead_holder(ah, rendered):
    login.root().mkdir(parents=True)
    login._write(login.root() / login.OWNER, {"holders": {"dead": 999999999}})
    assert login.browser_home(_environ(rendered)) == login.home()
    assert login.holders(login.root()) == {"master@a-1": os.getpid()}


def test_token_routing_lock_uses_the_shared_lock_in_a_new_parent(ah, tmp_path, monkeypatch):
    import fcntl

    from scripts import claude_quota_balancer as router

    cache = tmp_path / "new" / "nested" / "quota.json"
    monkeypatch.setattr(router, "_cache_path", lambda environ: cache)
    with login._token_lock({}) as held:
        assert Path(held.name) == cache.with_name("claude-route.lock")
        with cache.with_name("claude-route.lock").open() as contender:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _plain_shell(tmp_path, monkeypatch):
    operator = tmp_path / "plain"
    (operator / ".claude").mkdir(parents=True)
    (operator / ".claude" / "settings.json").write_text('{"forceLoginMethod": "claudeai"}')
    (operator / ".claude" / "CLAUDE.md").write_text("operator persona")
    (operator / ".claude.json").write_text(
        json.dumps({"hasCompletedOnboarding": True, login.ACCOUNT: OPERATOR_ACCOUNT})
    )
    monkeypatch.setenv("HOME", str(operator))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: operator))
    decoy = tmp_path / "process-claude"
    decoy.mkdir()
    (decoy / "CLAUDE.md").write_text("process persona")
    (decoy / ".claude.json").write_text(json.dumps({"decoy": True}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(decoy))
    for name in ("CLAUDE_CODE_HOME_DIR", "AGENTIHOOKS_CLAUDE_HOME"):
        monkeypatch.delenv(name, raising=False)
    environ = {key: value for key, value in _environ(operator).items() if key != "CLAUDE_CONFIG_DIR"}
    return operator, {**environ, "HOME": str(operator)}


def test_prepare_from_a_plain_shell_builds_from_the_default_claude_home(ah, tmp_path, monkeypatch):
    from scripts.routing import claude_ai

    operator, environ = _plain_shell(tmp_path, monkeypatch)
    _login(login.build(operator / ".claude"))
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(login, "keep", lambda *_: True)
    target, found = login.prepare(environ, tmp_path)
    assert (target, found) == (login.home(), "masteratexample_com")
    linked = claude_ai.session(environ, target, found)
    assert (Path(linked["CLAUDE_CONFIG_DIR"]) / "CLAUDE.md").read_text() == "operator persona"
    assert json.loads((target / login.CONFIG).read_text()) == {
        "hasCompletedOnboarding": True,
        login.ACCOUNT: MASTER_ACCOUNT,
    }


def test_browser_home_from_a_plain_shell_builds_from_the_default_claude_home(ah, tmp_path, monkeypatch):
    from scripts.routing import claude_ai

    _, environ = _plain_shell(tmp_path, monkeypatch)
    target = login.browser_home(environ)
    assert target == login.home()
    assert [path.name for path in target.iterdir()] == [login.CONFIG]
    linked = claude_ai._home(environ, 1)
    assert (linked / "CLAUDE.md").read_text() == "operator persona"
    assert json.loads((target / login.CONFIG).read_text()) == {"hasCompletedOnboarding": True}


GONE_PID = 2**30


@pytest.mark.feature("master-login-owner-drops-dead-holders")
def test_prune_drops_dead_holders_and_their_alone_mark_and_keeps_the_epoch(ah: Path) -> None:
    login.root(2).mkdir(parents=True)
    login._write(
        login.root(2) / login.OWNER,
        {"epoch": 309, "alone": "claude-login", "holders": {"master@a-1": os.getpid(), "claude-login": GONE_PID}},
    )
    assert login.prune_all() == {2: ["claude-login"]}
    assert json.loads((login.root(2) / login.OWNER).read_text()) == {
        "epoch": 309,
        "holders": {"master@a-1": os.getpid()},
    }


@pytest.mark.feature("master-login-owner-drops-dead-holders")
def test_prune_drops_an_alone_mark_whose_holder_is_gone(ah: Path) -> None:
    login.root(3).mkdir(parents=True)
    login._write(login.root(3) / login.OWNER, {"epoch": 4, "alone": "master@gone", "holders": {"x": os.getpid()}})
    assert login.prune_all() == {3: []}
    assert json.loads((login.root(3) / login.OWNER).read_text()) == {"epoch": 4, "holders": {"x": os.getpid()}}


@pytest.mark.feature("master-login-owner-drops-dead-holders")
def test_prune_leaves_live_records_unwritten_and_creates_no_slot(ah: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    login.root(1).mkdir(parents=True)
    kept = {"epoch": 2, "alone": "master@a-1", "holders": {"master@a-1": os.getpid()}}
    login._write(login.root(1) / login.OWNER, kept)

    def refuse(path: Path, doc: dict) -> None:
        raise AssertionError(f"rewrote {path}")

    monkeypatch.setattr(login, "_write", refuse)
    assert login.prune_all() == {}
    assert json.loads((login.root(1) / login.OWNER).read_text()) == kept
    assert not login.root(4).exists()


@pytest.mark.feature("master-login-owner-drops-dead-holders")
def test_a_master_launch_prunes_dead_holders_from_every_slot(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(rendered)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao")
    monkeypatch.setattr(login, "stored", lambda bao, number=None: {})
    monkeypatch.setattr(login, "keep", lambda *_: True)
    login.root(3).mkdir(parents=True)
    login._write(
        login.root(3) / login.OWNER, {"epoch": 9, "alone": "claude-login", "holders": {"claude-login": GONE_PID}}
    )
    login.prepare(_environ(rendered), tmp_path)
    assert json.loads((login.root(3) / login.OWNER).read_text()) == {"epoch": 9, "holders": {}}


def _started(pid: int) -> int:
    began = start_time(pid)
    assert began is not None
    return began


def _record(number: int = 1) -> dict[str, object]:
    return json.loads((login.root(number) / login.OWNER).read_text())


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_a_claim_stores_the_start_time_of_each_live_holder(ah: Path) -> None:
    login.claim("master@a-1", os.getppid())
    login.claim("master@a-2", os.getpid())
    assert _record()["starts"] == {"master@a-1": _started(os.getppid()), "master@a-2": _started(os.getpid())}
    assert login.holders(login.root()) == {"master@a-1": os.getppid(), "master@a-2": os.getpid()}


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_a_holder_whose_pid_was_reused_reads_dead_and_is_pruned(ah: Path) -> None:
    login.root(2).mkdir(parents=True)
    kept, reused = _started(os.getpid()), _started(os.getppid()) - 1
    login._write(
        login.root(2) / login.OWNER,
        {
            "epoch": 5,
            "alone": "claude-login",
            "holders": {"master@a-1": os.getpid(), "claude-login": os.getppid()},
            "starts": {"master@a-1": kept, "claude-login": reused},
        },
    )
    assert login.holders(login.root(2)) == {"master@a-1": os.getpid()}
    assert login.prune_all() == {2: ["claude-login"]}
    assert _record(2) == {"epoch": 5, "holders": {"master@a-1": os.getpid()}, "starts": {"master@a-1": kept}}


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_prune_leaves_no_start_times_when_every_holder_is_dead(ah: Path) -> None:
    login.root(2).mkdir(parents=True)
    login._write(
        login.root(2) / login.OWNER, {"epoch": 5, "holders": {"master@a-1": GONE_PID}, "starts": {"master@a-1": 7}}
    )
    assert login.prune_all() == {2: ["master@a-1"]}
    assert _record(2) == {"epoch": 5, "holders": {}}


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_a_claim_takes_the_name_of_a_holder_whose_pid_was_reused(ah: Path) -> None:
    login.root().mkdir(parents=True)
    reused = {"master@a-1": os.getppid(), "other": os.getpid()}
    login._write(
        login.root() / login.OWNER,
        {"epoch": 3, "holders": reused, "starts": {name: _started(pid) + 1 for name, pid in reused.items()}},
    )
    assert login.claim("master@a-1", os.getpid()) == 4
    assert _record() == {
        "epoch": 4,
        "holders": {"master@a-1": os.getpid()},
        "starts": {"master@a-1": _started(os.getpid())},
    }


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_a_claim_without_a_readable_start_time_keeps_no_former_one(ah: Path) -> None:
    login.root().mkdir(parents=True)
    login._write(
        login.root() / login.OWNER, {"epoch": 3, "holders": {"master@a-1": GONE_PID}, "starts": {"master@a-1": 7}}
    )
    login.claim("master@a-1", GONE_PID + 1)
    assert _record() == {"epoch": 4, "holders": {"master@a-1": GONE_PID + 1}}


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_a_record_without_a_start_time_counts_its_holder_by_pid(ah: Path) -> None:
    login.root().mkdir(parents=True)
    login._write(login.root() / login.OWNER, {"epoch": 3, "holders": {"master@a-1": os.getppid(), "gone": GONE_PID}})
    assert login.holders(login.root()) == {"master@a-1": os.getppid()}


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_release_drops_only_the_start_time_of_its_own_holder(ah: Path, rendered: Path) -> None:
    login.claim("other", os.getppid())
    login.claim("master@a-1", os.getpid())
    login.release(login.home(), _environ(rendered))
    assert _record() == {
        "epoch": 2,
        "holders": {"other": os.getppid()},
        "starts": {"other": _started(os.getppid())},
    }


@pytest.mark.feature("login-folder-current")
@pytest.mark.parametrize("inside", ["claude-ai/quick_master/claude", "master-login-4/claude", "master-token/m/claude"])
@pytest.mark.parametrize("built", ["prepare", "browser_home"])
def test_a_launch_from_inside_a_login_folder_builds_from_the_default_claude_home(
    ah: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inside: str, built: str
) -> None:
    from scripts.routing import claude_ai

    operator, environ = _plain_shell(tmp_path, monkeypatch)
    held = ah / inside
    held.mkdir(parents=True)
    (held / "CLAUDE.md").write_text("four days old")
    (held / "settings.json").write_text("{}")
    (held / login.CONFIG).write_text(json.dumps({"stale": True}))
    environ = {**environ, "CLAUDE_CONFIG_DIR": str(held)}
    if built == "prepare":
        monkeypatch.setattr(openbao_kv, "from_env", lambda _: None)
        monkeypatch.setattr(login, "keep", lambda *_: True)
        _login(login.build(operator / ".claude"))
        target, _ = login.prepare(environ, tmp_path)
    else:
        target = getattr(login, built)(environ)
    assert "stale" not in json.loads((target / login.CONFIG).read_text())
    number = next(number for number in login.numbers() if login.home(number) == target)
    linked = claude_ai._home(environ, number)
    assert (linked / "CLAUDE.md").read_text() == "operator persona"
