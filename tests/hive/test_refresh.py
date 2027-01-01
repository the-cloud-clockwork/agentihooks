import json
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth, cli, hive_state, registry, server
from scripts.swarm import store
from tests.joined_server import joined

BAD_REFRESH_BODY = "the body must be a JSON object with a string ledger_credential"
NO_MEMBER = "the ledger credential belongs to no hive member"


@pytest.fixture
def admin() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture
def hive(admin: Any) -> Iterator[str]:
    httpd = joined(server.make_server(admin, "127.0.0.1", 0))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_a_refresh_puts_a_member_lost_from_the_index_back(admin: Any) -> None:
    grant = auth.mint(admin, "laptop")
    hive_state.indexed(admin, grant["id"], False)

    assert auth.refresh(admin, grant["ledger_credential"]) == {"id": grant["id"], "name": "laptop"}

    assert hive_state.index(admin) == [grant["id"]]
    assert admin.smembers(auth.INDEX) == {grant["id"]}


def test_a_refresh_changes_no_stored_login(admin: Any) -> None:
    grant = auth.mint(admin, "laptop")
    held = admin.hgetall(auth._store(admin).watch_key)

    auth.refresh(admin, grant["ledger_credential"])

    assert held and admin.hgetall(auth._store(admin).watch_key) == held
    assert auth.ledger_member(admin, grant["ledger_credential"]) == grant["id"]


@pytest.fixture
def pod(admin: Any, hive: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    grant = _joined(admin, hive, tmp_path, monkeypatch)
    monkeypatch.setattr(registry, "member_name", lambda: "worker-hive-7c9f")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_POD_IDENTITY", raising=False)
    bodies: list[Any] = []
    urlopen = urllib.request.urlopen

    def recorded(request: urllib.request.Request, **options: Any) -> Any:
        bodies.append(request.data)
        return urlopen(request, **options)

    monkeypatch.setattr(urllib.request, "urlopen", recorded)
    return SimpleNamespace(credential=grant["ledger_credential"], invite=str(tmp_path / "hive.env"), sent=bodies)


@pytest.mark.feature("hive-refresh-names-its-pod")
@pytest.mark.parametrize("command", ["refresh", "join"])
@pytest.mark.parametrize(
    ("switch", "named"),
    [(None, ', "member": "worker-hive-7c9f"'), ("", ""), ("false", ""), ("true", ', "member": "worker-hive-7c9f"')],
)
def test_a_hive_names_its_pod_in_a_refresh_and_a_join_only_when_switched_on(
    pod: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, command: str, switch: str | None, named: str
) -> None:
    if switch is not None:
        monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", switch)

    assert cli.main([command, *([pod.invite] if command == "join" else [])]) == 0

    assert pod.sent == [f'{{"ledger_credential": "{pod.credential}"{named}}}'.encode()]


def _hive_environ(hive: str, grant: dict[str, str], home: Path) -> dict[str, str]:
    return {
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_DEPLOYMENT": "distributed",
        "AGENTIHOOKS_HIVE_ID": grant["id"],
        "AGENTIHOOKS_HIVE_URL": hive,
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": grant["ledger_credential"],
    }


@pytest.mark.feature("hive-refresh-names-its-pod")
def test_two_pods_that_refresh_in_turn_are_both_answered_until_a_revoke(
    admin: Any, hive: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = auth.mint(admin, "laptop")
    pods: dict[str, dict[str, str]] = {}
    for pod in ("pod-0", "pod-1"):
        (tmp_path / pod).mkdir()
        pods[pod] = {**_hive_environ(hive, grant, tmp_path / pod), "AGENTIHOOKS_HIVE_POD_IDENTITY": "true"}

    for pod in ("pod-0", "pod-1", "pod-0"):
        monkeypatch.setattr(registry, "member_name", lambda pod=pod: pod)
        assert cli.refresh_env(pods[pod]) == grant["id"]

    auth.revoke(admin, grant["id"])
    for environ in pods.values():
        with pytest.raises(auth.HiveError, match=f"^{NO_MEMBER}$"):
            cli.refresh_env(environ)


@pytest.mark.parametrize("credential", ["", "not-a-member"])
def test_an_unknown_ledger_credential_is_refused(admin: Any, credential: str) -> None:
    with pytest.raises(auth.HiveError, match=f"^{NO_MEMBER}$"):
        auth.refresh(admin, credential)

    assert hive_state.index(admin) == []


def test_a_revoked_member_cannot_refresh(admin: Any) -> None:
    grant = auth.mint(admin, "laptop")
    auth.revoke(admin, grant["id"])

    with pytest.raises(auth.HiveError, match=f"^{NO_MEMBER}$"):
        auth.refresh(admin, grant["ledger_credential"])

    assert hive_state.index(admin) == []


def test_a_refresh_cannot_restore_a_member_revoked_after_its_lookup(
    admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = auth.mint(admin, "laptop")
    indexed = hive_state.indexed

    def revoke_before_index(client: Any, member_id: str, present: bool) -> None:
        monkeypatch.setattr(hive_state, "indexed", indexed)
        auth.revoke(client, member_id)
        indexed(client, member_id, present)

    monkeypatch.setattr(hive_state, "indexed", revoke_before_index)
    with pytest.raises(auth.HiveError, match="belongs to no hive member"):
        auth.refresh(admin, grant["ledger_credential"])
    assert grant["id"] not in auth.members(admin)
    assert hive_state.index(admin) == []


def test_a_store_refusal_during_refresh_is_reported(admin: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.storage.errors import NotPermitted

    grant = auth.mint(admin, "laptop")

    def refuse(*args: Any) -> None:
        raise NotPermitted("NOPERM")

    monkeypatch.setattr(hive_state, "indexed", refuse)

    with pytest.raises(auth.StoreRefused, match=r"^the hive state store refused the refreshed member \(NOPERM\)$"):
        auth.refresh(admin, grant["ledger_credential"])


def test_the_refresh_endpoint_answers_with_the_refreshed_grant(admin: Any, hive: str) -> None:
    grant = auth.mint(admin, "laptop")
    body = json.dumps({"ledger_credential": grant["ledger_credential"]}).encode()

    with urllib.request.urlopen(urllib.request.Request(hive + "/hive/refresh", data=body), timeout=5) as response:
        assert json.load(response) == {"id": grant["id"], "name": "laptop"}


@pytest.mark.parametrize(
    ("body", "status", "error"),
    [
        (b'{"ledger_credential": "nobody"}', 403, NO_MEMBER),
        (b'{"code": "x"}', 400, BAD_REFRESH_BODY),
        (b'{"ledger_credential": 1}', 400, BAD_REFRESH_BODY),
        (b"not json", 400, BAD_REFRESH_BODY),
        (b'["ledger_credential"]', 400, BAD_REFRESH_BODY),
    ],
)
def test_the_refresh_endpoint_refuses_bad_credentials_and_bodies(
    hive: str, body: bytes, status: int, error: str
) -> None:
    request = urllib.request.Request(hive + "/hive/refresh", data=body, method="POST")

    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)

    assert refused.value.code == status
    assert json.load(refused.value) == {"error": error}


def _joined(admin: Any, hive: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    grant = auth.mint(admin, "laptop")
    auth.write_env(tmp_path, hive, grant)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", grant["id"])
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", hive)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", grant["ledger_credential"])
    return grant


@pytest.mark.parametrize("from_process", [True, False])
def test_cli_refresh_rewrites_hive_env_through_the_join_service(
    admin: Any,
    hive: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    from_process: bool,
) -> None:
    grant = _joined(admin, hive, tmp_path, monkeypatch)
    if not from_process:
        for name in ("AGENTIHOOKS_HIVE_ID", "AGENTIHOOKS_HIVE_URL", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL"):
            monkeypatch.delenv(name)

    assert cli.main(["refresh"]) == 0

    saved = tmp_path / "hive.env"
    assert capsys.readouterr().out == f"refreshed the credential of hive member {grant['id']}; it is in {saved}\n"
    assert saved.read_text() == (
        f"AGENTIHOOKS_HIVE_ID={grant['id']}\nAGENTIHOOKS_HIVE_NAME=laptop\nAGENTIHOOKS_HIVE_URL={hive}\n"
        f"AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL={grant['ledger_credential']}\n"
    )


@pytest.mark.parametrize("unset", ["AGENTIHOOKS_HIVE_URL", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL"])
def test_cli_refresh_without_a_joined_hive_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], unset: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", "led")
    monkeypatch.delenv(unset)

    assert cli.main(["refresh"]) == 1

    assert capsys.readouterr().err == (
        "hive refresh refused: this host has not joined a hive: "
        "AGENTIHOOKS_HIVE_URL and AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL must both be set\n"
    )
    assert not (tmp_path / "hive.env").exists()


def test_cli_refresh_refuses_plain_http_off_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "http://hive.example:8770")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", "led")

    assert cli.main(["refresh"]) == 1

    assert capsys.readouterr().err == (
        "hive refresh refused: a refresh off loopback carries credentials, so the hive URL must be https\n"
    )


def test_the_refresh_command_is_listed_with_its_help() -> None:
    listed: Any = cli._parser()._subparsers
    helps = {action.dest: action.help for action in listed._group_actions[0]._choices_actions}

    assert helps["refresh"] == "Mint a new bus credential for this hive through its hive endpoint"


def test_the_hive_home_comes_from_the_mapping_then_the_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "process"))

    assert registry.home({"AGENTIHOOKS_HOME": str(tmp_path / "given")}) == tmp_path / "given"
    assert registry.home({}) == tmp_path / "process"
    monkeypatch.delenv("AGENTIHOOKS_HOME")
    assert registry.home({}) == Path.home() / ".agentihooks"


@pytest.mark.parametrize(("deployment", "adopted"), [("distributed", True), ("local", False)])
def test_a_member_the_process_env_left_behind_yields_to_the_saved_member_of_a_joined_hive(
    admin: Any, hive: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deployment: str, adopted: bool
) -> None:
    left = auth.mint(admin, "pod-before-restart")
    grant = _joined(admin, hive, tmp_path, monkeypatch)
    environ = {**_hive_environ(hive, left, tmp_path), "AGENTIHOOKS_DEPLOYMENT": deployment}

    store._adopt_saved_member(environ)

    now = grant if adopted else left
    assert environ["AGENTIHOOKS_HIVE_ID"] == now["id"]
    assert environ["AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL"] == now["ledger_credential"]


@pytest.mark.parametrize("held", [{}, {"AGENTIHOOKS_HIVE_ID": "given"}])
def test_a_process_that_names_no_other_member_keeps_what_it_has(
    admin: Any, hive: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: dict[str, str]
) -> None:
    _joined(admin, hive, tmp_path, monkeypatch)
    environ = {"AGENTIHOOKS_HOME": str(tmp_path), "AGENTIHOOKS_DEPLOYMENT": "distributed", **held}
    before = dict(environ)

    store._adopt_saved_member(environ)

    assert environ == before


@pytest.mark.feature("confirm-never-holds-prompt")
def test_a_local_ledger_never_loads_the_hive_commands_for_its_member(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "scripts.hive.cli", None)
    monkeypatch.delattr("scripts.hive.cli", raising=False)
    environ = {"AGENTIHOOKS_DEPLOYMENT": "local", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "kept"}
    store._adopt_saved_member(environ)
    assert environ["AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL"] == "kept"


@pytest.mark.parametrize(
    ("lines", "member"),
    [
        (None, {}),
        (["AGENTIHOOKS_HIVE_ID=", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL="], {}),
        (["AGENTIHOOKS_HIVE_ID=a", "OTHER=b"], {"AGENTIHOOKS_HIVE_ID": "a"}),
        (
            ["AGENTIHOOKS_HIVE_ID=a", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL=x=y"],
            {"AGENTIHOOKS_HIVE_ID": "a", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "x=y"},
        ),
    ],
)
def test_the_saved_member_holds_only_its_set_id_and_ledger_credential(
    tmp_path: Path, lines: list[str] | None, member: dict[str, str]
) -> None:
    if lines is not None:
        (tmp_path / "hive.env").write_text("".join(f"{line}\n" for line in lines))

    assert cli.saved_member({"AGENTIHOOKS_HOME": str(tmp_path)}) == member


SCHEDULER_SUFFIXES = ("entries", "due", "pending", "retired", "dispatch-lock")


def test_a_daemon_first_start_keys_every_scheduler_key_under_the_member_it_is_now(
    admin: Any, hive: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import daemon
    from scripts.scheduler.core import Scheduler, bucket
    from scripts.swarm import commands
    from scripts.swarm.keyspace import ROOT

    monkeypatch.setattr(daemon, "hive_id", commands.hive_id)
    left = auth.mint(admin, "pod-before-recreate")
    grant = _joined(admin, hive, tmp_path, monkeypatch)
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", left["id"])
    monkeypatch.setenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", left["ledger_credential"])
    monkeypatch.setattr(store, "_pooled_client", lambda pid: admin)
    monkeypatch.setattr(daemon, "clients", lambda source: (source, source))
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", lambda environ, worker, attempted_at: (None, attempted_at))
    monkeypatch.setattr(daemon.github_app_cli, "renew", lambda renewed, now: renewed)
    monkeypatch.setattr(daemon, "publish_headroom", lambda redis, waiter, local_id, stop: None)
    started: list[tuple[str, list[str]]] = []

    def beat(redis: Any, local_id: str) -> None:
        scheduler = Scheduler(RedisStateStore(redis, bucket()), machine="pod")
        started.append((local_id, [scheduler.key(suffix) for suffix in SCHEDULER_SUFFIXES]))
        raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "beat", beat)

    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: daemon.clients(store.redis_client()))

    own = f"{ROOT}:hive:{grant['id']}:scheduler:pod"
    assert started == [(grant["id"], [f"{own}:{suffix}" for suffix in SCHEDULER_SUFFIXES])]
