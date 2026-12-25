"""What a hive that joins a stack on its own NATS is told when the join endpoint holds no NATS signer."""

import json
import os
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotenv import dotenv_values

from scripts.events import config, nkey
from scripts.events.config import BusConfig
from scripts.hive import auth, bus_revocations, cli, join, nats_grant, own_bus, server

pytestmark = pytest.mark.unit

ADDRESS = "nats://stack-nats:4222"
RECORD = "openbao:k8s/stack-bus"
OWN = {config.BACKEND_ENV: "nats", config.URL_ENV: ADDRESS}
Answer = Callable[..., dict[str, Any]]


@pytest.fixture
def answer(monkeypatch: pytest.MonkeyPatch) -> Answer:
    monkeypatch.setattr(server.auth, "refresh", lambda redis, credential: {"id": "m1", "name": "hive-m1"})
    monkeypatch.setattr(server.auth, "member_of", lambda redis, credential: None)
    monkeypatch.setattr(server.auth, "masters", lambda redis: frozenset())
    monkeypatch.setattr(bus_revocations, "issued", lambda redis: None)
    monkeypatch.delenv("AGENTIHOOKS_SWARM_REDIS_URL", raising=False)

    def answered(settings: dict[str, str], signer: nats_grant.Signer | None = None) -> dict[str, Any]:
        with monkeypatch.context() as endpoint:
            for name, value in settings.items():
                endpoint.setenv(name, value)
            found = server._grant(object(), "led", signer)  # pyright: ignore[reportArgumentType]
        return json.loads(json.dumps(found))

    return answered


def _refreshed(monkeypatch: pytest.MonkeyPatch, home: Path, grant: dict[str, Any], **environ: str) -> dict[str, Any]:
    monkeypatch.setattr(cli, "_post", lambda *args: grant)
    member = {
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_HIVE_URL": "https://hub.example.test",
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "led",
        **environ,
    }
    assert cli.refresh_env(member) == "m1"
    return dict(dotenv_values(home / auth.ENV_FILE))


@pytest.mark.feature("join-answer-own-bus")
def test_a_member_of_a_stack_on_its_own_nats_gets_its_store_and_bus(
    answer: Answer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = answer(OWN)
    saved = _refreshed(monkeypatch, tmp_path, grant)

    found = BusConfig.from_environ(saved)
    assert (found.backend, found.url, found.provision, found.scoped) == ("nats", ADDRESS, False, False)
    assert found.credentials is None
    assert config.on_records({**saved, "REDIS_URL": "redis://cache.example.test/0"})
    assert config.CREATE_ENV not in saved


@pytest.mark.feature("join-answer-own-bus")
def test_a_member_of_a_scoped_stack_is_told_so(answer: Answer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = _refreshed(monkeypatch, tmp_path, answer({**OWN, config.SCOPED_ENV: "1"}))

    assert BusConfig.from_environ(saved).scoped


@pytest.mark.feature("join-answer-own-bus")
def test_a_login_goes_out_as_its_openbao_reference_and_replaces_a_kept_login(
    answer: Answer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / auth.NATS_CREDS_FILE).write_text("an earlier login")
    (tmp_path / auth.ENV_FILE).write_text("AGENTIHOOKS_HIVE_ID=m1\n")

    grant = answer({**OWN, config.CREDENTIALS_ENV: RECORD})
    saved = _refreshed(monkeypatch, tmp_path, grant)

    assert own_bus.FIELDS - grant.keys() == {"bus_scoped"}
    assert saved[config.CREDENTIALS_ENV] == RECORD
    assert saved[config.URL_ENV] == ADDRESS
    assert (tmp_path / auth.ENV_FILE).read_text().count(config.BIND_ENV) == 1


@pytest.mark.feature("join-answer-own-bus")
def test_the_settings_stay_the_same_over_a_second_refresh(
    answer: Answer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = answer(OWN)
    first = _refreshed(monkeypatch, tmp_path, grant)

    assert _refreshed(monkeypatch, tmp_path, grant, **{config.URL_ENV: ADDRESS}) == first
    assert first["AGENTIHOOKS_SWARM_STORE"] == "records"


@pytest.mark.feature("join-answer-own-bus")
def test_a_join_without_a_bus_address_in_its_invite_saves_the_stacks_own(
    answer: Answer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = answer(OWN)
    monkeypatch.setattr(cli, "_post", lambda *args: grant)
    home, invite = tmp_path / "home", tmp_path / "invite"
    home.mkdir()
    (home / auth.ENV_FILE).write_text(f"{config.URL_ENV}=nats://former-stack:4222\n")
    invite.write_text(auth.env_text("https://hub.example.test", {"id": "m1", "ledger_credential": "led"}))

    environ = {"AGENTIHOOKS_HOME": str(home), config.URL_ENV: "nats://former-stack:4222"}
    assert join.enroll(invite, environ) == "m1"

    saved = dotenv_values(home / auth.ENV_FILE)
    assert (saved[config.URL_ENV], saved[config.STORE_ENV]) == (ADDRESS, "records")


@pytest.mark.feature("join-answer-own-bus")
def test_the_address_of_an_invite_is_the_only_one_saved(
    answer: Answer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = answer(OWN)
    monkeypatch.setattr(cli, "_post", lambda *args: grant)
    outside, invite = "nats://bus.example.test:4222", tmp_path / "invite"
    text = auth.env_text("https://hub.example.test", {"id": "m1", "ledger_credential": "led"})
    invite.write_text(f"{text}{config.BACKEND_ENV}=nats\n{config.URL_ENV}={outside}\n")

    assert join.enroll(invite, {"AGENTIHOOKS_HOME": str(tmp_path)}) == "m1"

    lines = (tmp_path / auth.ENV_FILE).read_text().splitlines()
    assert {line for line in lines if line.startswith(f"{config.URL_ENV}=")} == {f"{config.URL_ENV}={outside}"}
    assert f"{config.STORE_ENV}=records" in lines


@pytest.mark.feature("join-answer-own-bus")
def test_an_invite_to_a_scoped_bus_refuses_an_unscoped_stack(
    answer: Answer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    invite, environ = tmp_path / "invite", {"AGENTIHOOKS_HOME": str(tmp_path / "home")}
    text = auth.env_text("https://hub.example.test", {"id": "m1", "ledger_credential": "led", "bus_scoped": True})
    invite.write_text(text)
    scoped, unscoped = answer({**OWN, config.SCOPED_ENV: "1"}), answer(OWN)

    monkeypatch.setattr(cli, "_post", lambda *args: unscoped)
    with pytest.raises(auth.HiveError, match="offered an unscoped bus"):
        join.enroll(invite, environ)
    assert not (tmp_path / "home" / auth.ENV_FILE).exists()

    monkeypatch.setattr(cli, "_post", lambda *args: scoped)
    assert join.enroll(invite, environ) == "m1"


@pytest.mark.feature("join-answer-own-bus")
def test_an_address_the_host_names_by_hand_stays(
    answer: Answer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    by_hand = {config.URL_ENV: "nats://bus.example.test:4222"}

    saved = _refreshed(monkeypatch, tmp_path, answer(OWN), **by_hand)

    assert not {config.URL_ENV, config.BACKEND_ENV, config.STORE_ENV, config.BIND_ENV} & saved.keys()


@pytest.mark.parametrize(
    "settings",
    [
        {**OWN, config.URL_ENV: "nats://swarm:hidden-word@stack-nats:4222"},
        {**OWN, config.CREDENTIALS_ENV: "/run/hidden-word.creds"},
        {**OWN, config.CREDENTIALS_ENV: f"{config.INLINE_CREDENTIALS}\nhidden-word"},
    ],
)
@pytest.mark.feature("join-answer-own-bus")
def test_no_login_value_is_sent(answer: Answer, settings: dict[str, str]) -> None:
    grant = answer(settings)

    assert not own_bus.FIELDS & grant.keys()
    assert "hidden-word" not in json.dumps(grant)


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {config.BACKEND_ENV: "memory", config.URL_ENV: ADDRESS},
        {config.BACKEND_ENV: "nats"},
        {**OWN, config.STORE_ENV: "redis"},
        {**OWN, "AGENTIHOOKS_SWARM_REDIS_URL": "redis://keys.example.test/0"},
    ],
)
@pytest.mark.feature("join-answer-own-bus")
def test_a_stack_that_is_not_on_its_own_nats_records_sends_no_bus(answer: Answer, settings: dict[str, str]) -> None:
    assert not own_bus.FIELDS & answer(settings).keys()


@pytest.mark.feature("join-answer-own-bus")
def test_the_saved_bus_of_another_stack_on_the_endpoints_host_is_not_sent(answer: Answer, tmp_path: Path) -> None:
    saved = tmp_path / config.ROOT_BUS_FILE
    saved.parent.mkdir()
    saved.write_text(f"{config.BACKEND_ENV}=nats\n{config.URL_ENV}=nats://other-stack:4222\n")

    grant = answer({"AGENTIHOOKS_HOME": str(tmp_path)})

    assert not own_bus.FIELDS & grant.keys()
    assert "other-stack" not in json.dumps(grant)


@pytest.mark.feature("join-answer-own-bus")
def test_a_stack_with_a_signer_answers_as_before(answer: Answer) -> None:
    operator, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    signer = nats_grant.Signer(operator, account, "system", "nats://signed:4222", operator.public, {"m1": ("rig",)})

    grant = answer({**OWN, config.STORE_ENV: "records"}, signer)

    assert nkey.parse_creds(grant.pop("nats_credentials"))
    assert grant == {
        "id": "m1",
        "name": "hive-m1",
        "bus_url": "nats://signed:4222",
        "bus_scoped": True,
        "bus_swarms": ["rig"],
        "redis_url": "",
    }


@pytest.mark.parametrize(
    ("settings", "named"),
    [
        ({**OWN, config.URL_ENV: "nats://swarm:hidden-word@stack-nats:4222"}, config.URL_ENV),
        ({**OWN, config.CREDENTIALS_ENV: "/run/hidden-word.creds"}, config.CREDENTIALS_ENV),
        (OWN, ""),
    ],
)
@pytest.mark.feature("join-answer-own-bus")
def test_the_endpoint_names_the_setting_it_withholds_and_never_its_value(
    settings: dict[str, str], named: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM_REDIS_URL", raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    served = SimpleNamespace(server_address=("", 1), serve_forever=lambda: None)
    monkeypatch.setattr(cli, "redis_client", lambda: object())
    monkeypatch.setattr(cli, "_signer", lambda: None)
    monkeypatch.setattr(cli, "_sweep_logins", lambda: None)
    monkeypatch.setattr(cli.auth, "settle_masters", lambda *_: None)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(cli.server, "make_server", lambda *_, **__: served)

    assert cli._serve(Namespace(tls_cert=None, tls_key=None, host="127.0.0.1", port=1)) == 0

    told = capsys.readouterr()
    assert "hidden-word" not in told.out + told.err
    assert (f"{named} holds a login" in told.err) if named else told.err == ""
    assert os.environ[config.URL_ENV] == settings[config.URL_ENV]
