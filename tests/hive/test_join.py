import os
from pathlib import Path

import pytest
from dotenv import dotenv_values

from scripts import openbao_kv
from scripts.hive import auth, cli
from scripts.swarm_ledger import ledger_link


@pytest.fixture
def invitation(tmp_path, monkeypatch):
    home = tmp_path / "joined"
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "https://previous-hub.example.test")
    invite = tmp_path / "invite"
    invite.write_text(
        auth.env_text(
            "https://hub.example.test",
            {
                "id": "fixture-member",
                "ledger_credential": "fixture-invite",
                "redis_url": "redis://retired.example.test/0",
            },
        )
    )
    with invite.open("a") as stream:
        stream.write(
            "AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL=nats://bus.example.test:4222\nAGENTIHOOKS_SWARM_URL=https://ledger.example.test\n"
        )
    return invite, home


def test_one_invite_joins_a_machine_and_saves_the_refreshed_nats_grant(invitation, monkeypatch, capsys):
    invite, home = invitation
    calls = []

    def refresh(url, path, body, action, environ):
        assert environ is os.environ
        calls.append((url, path, body, action))
        return {
            "id": "fixture-member",
            "redis_url": "redis://refreshed.example.test/0",
            "nats_credentials": "fixture nats credentials\n",
            "bus_scoped": True,
        }

    monkeypatch.setattr(cli, "_post", refresh)
    assert cli.main(["join", str(invite)]) == 0
    assert calls == [("https://hub.example.test", "/hive/refresh", {"ledger_credential": "fixture-invite"}, "join")]
    saved = dotenv_values(home / auth.ENV_FILE)
    assert saved["AGENTIHOOKS_BUS"] == "nats"
    assert saved["AGENTIHOOKS_BUS_URL"] == "nats://bus.example.test:4222"
    assert saved["AGENTIHOOKS_SWARM_URL"] == "https://ledger.example.test"
    assert saved["AGENTIHOOKS_HIVE_ID"] == "fixture-member"
    assert saved["AGENTIHOOKS_HIVE_URL"] == "https://hub.example.test"
    assert saved["AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL"] == "fixture-invite"
    assert "AGENTIHOOKS_HIVE_REDIS_URL" not in saved
    assert saved["AGENTIHOOKS_BUS_SCOPED"] == "1"
    assert saved["AGENTIHOOKS_DEPLOYMENT"] == "distributed"
    creds = Path(saved["AGENTIHOOKS_BUS_CREDENTIALS"])
    assert creds.read_text() == "fixture nats credentials\n"
    assert creds.stat().st_mode & 0o777 == 0o600
    assert (home / auth.ENV_FILE).stat().st_mode & 0o777 == 0o600
    output = capsys.readouterr()
    assert output.out == f"joined hive member fixture-member; it is in {home / auth.ENV_FILE}\n"
    assert output.err == ""
    assert "fixture-invite" not in output.out + output.err
    assert "fixture nats credentials" not in output.out + output.err


@pytest.mark.feature("hive-invite-ledger-address")
@pytest.mark.parametrize("after_refresh", [False, True])
def test_an_invite_address_reaches_the_ledger_client(
    invitation: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, after_refresh: bool
) -> None:
    invite, home = invitation
    monkeypatch.delenv("AGENTIHOOKS_HIVE_URL")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", raising=False)
    monkeypatch.setattr(cli, "_post", lambda *args: {"id": "fixture-member"})

    assert cli.main(["join", str(invite)]) == 0
    if after_refresh:
        assert cli.main(["refresh"]) == 0

    saved = dotenv_values(home / auth.ENV_FILE)
    assert saved["SWARM_URL"] == "https://ledger.example.test"
    assert ledger_link.base(saved) == "https://ledger.example.test"


def _unscoped(*args):
    return {
        "id": "fixture-member",
        "redis_url": "redis://refreshed.example.test/0",
        "nats_credentials": "fixture nats credentials\n",
    }


def test_a_legacy_invite_still_joins_with_an_unscoped_bus_credential(invitation, monkeypatch):
    invite, home = invitation
    monkeypatch.setattr(cli, "_post", _unscoped)
    assert cli.main(["join", str(invite)]) == 0
    saved = dotenv_values(home / auth.ENV_FILE)
    assert "AGENTIHOOKS_BUS_SCOPED" not in saved
    assert Path(saved["AGENTIHOOKS_BUS_CREDENTIALS"]).read_text() == "fixture nats credentials\n"


def test_a_scoped_invite_joins_with_a_scoped_bus_credential(invitation, monkeypatch):
    invite, home = invitation
    with invite.open("a") as stream:
        stream.write("AGENTIHOOKS_BUS_SCOPED=1\n")
    monkeypatch.setattr(cli, "_post", lambda *args: {**_unscoped(), "bus_scoped": True})
    assert cli.main(["join", str(invite)]) == 0
    saved = dotenv_values(home / auth.ENV_FILE)
    assert saved["AGENTIHOOKS_BUS_SCOPED"] == "1"
    assert Path(saved["AGENTIHOOKS_BUS_CREDENTIALS"]).read_text() == "fixture nats credentials\n"


def test_a_scoped_invite_refuses_a_kept_unscoped_bus_credential_when_the_hive_grants_none(
    invitation, monkeypatch, capsys
):
    invite, home = invitation
    with invite.open("a") as stream:
        stream.write("AGENTIHOOKS_BUS_SCOPED=1\n")
    home.mkdir()
    (home / auth.NATS_CREDS_FILE).write_text("kept unscoped credentials\n")
    saved = home / auth.ENV_FILE
    saved.write_text("AGENTIHOOKS_HIVE_ID=fixture-member\n")
    monkeypatch.setattr(cli, "_post", lambda *args: {"id": "fixture-member", "redis_url": "redis://r/0"})
    assert cli.main(["join", str(invite)]) == 1
    assert saved.read_text() == "AGENTIHOOKS_HIVE_ID=fixture-member\n"
    assert "unscoped bus credential" in capsys.readouterr().err


def test_a_join_without_a_granted_credential_keeps_the_scoped_one_it_saved(invitation, monkeypatch):
    invite, home = invitation
    with invite.open("a") as stream:
        stream.write("AGENTIHOOKS_BUS_SCOPED=1\n")
    home.mkdir()
    (home / auth.NATS_CREDS_FILE).write_text("kept scoped credentials\n")
    (home / auth.ENV_FILE).write_text(
        "AGENTIHOOKS_HIVE_ID=fixture-member\nAGENTIHOOKS_BUS_SCOPED=1\nAGENTIHOOKS_BUS_SWARMS=demo,other\n"
    )
    monkeypatch.setattr(cli, "_post", lambda *args: {"id": "fixture-member", "redis_url": "redis://r/0"})
    assert cli.main(["join", str(invite)]) == 0
    saved = dotenv_values(home / auth.ENV_FILE)
    assert Path(saved["AGENTIHOOKS_BUS_CREDENTIALS"]).read_text() == "kept scoped credentials\n"
    assert saved["AGENTIHOOKS_BUS_SCOPED"] == "1"
    assert saved["AGENTIHOOKS_BUS_SWARMS"] == "demo,other"


def test_join_refuses_an_unscoped_bus_credential_and_keeps_the_current_membership(invitation, monkeypatch, capsys):
    invite, home = invitation
    with invite.open("a") as stream:
        stream.write("AGENTIHOOKS_BUS_SCOPED=1\n")
    home.mkdir()
    saved = home / auth.ENV_FILE
    saved.write_text("previous membership\n")
    monkeypatch.setattr(cli, "_post", _unscoped)
    assert cli.main(["join", str(invite)]) == 1
    assert saved.read_text() == "previous membership\n"
    assert not (home / auth.NATS_CREDS_FILE).exists()
    err = capsys.readouterr().err
    assert err == (
        "hive join refused: the hive offered an unscoped bus credential; ask its hub to list this member's swarms\n"
    )
    assert "fixture nats credentials" not in err


def test_a_refused_invite_keeps_the_current_membership(invitation, monkeypatch, capsys):
    invite, home = invitation
    home.mkdir()
    saved = home / auth.ENV_FILE
    saved.write_text("previous membership\n")

    def refused(*args):
        raise auth.HiveError("invite refused")

    monkeypatch.setattr(cli, "_post", refused)
    assert cli.main(["join", str(invite)]) == 1
    assert saved.read_text() == "previous membership\n"
    assert "invite refused" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["", "AGENTIHOOKS_HIVE_URL=https://hub.example.test\n"])
def test_an_incomplete_invite_is_refused_before_contacting_the_hub(invitation, monkeypatch, content, capsys):
    invite, home = invitation
    invite.write_text(content)
    monkeypatch.setattr(cli, "_post", lambda *args: pytest.fail("invalid invite reached hub"))
    assert cli.main(["join", str(invite)]) == 1
    assert capsys.readouterr().err == "hive join refused: the invite needs a hive id, endpoint and ledger credential\n"
    assert not (home / auth.ENV_FILE).exists()


def test_an_unreadable_invite_is_reported_without_joining(invitation, capsys):
    invite, home = invitation
    assert cli.main(["join", str(invite / "missing")]) == 1
    assert "the invite file could not be read" in capsys.readouterr().err
    assert not (home / auth.ENV_FILE).exists()


def test_a_grant_for_another_member_does_not_replace_membership(invitation, monkeypatch, capsys):
    invite, home = invitation
    home.mkdir()
    saved = home / auth.ENV_FILE
    saved.write_text("previous membership\n")
    monkeypatch.setattr(cli, "_post", lambda *args: {"id": "another-member"})
    assert cli.main(["join", str(invite)]) == 1
    assert capsys.readouterr().err == "hive join refused: the hive answered for a different invited member\n"
    assert saved.read_text() == "previous membership\n"


@pytest.mark.parametrize("separator", [r"\n", r"\r"])
def test_multiline_invite_settings_are_refused_before_refresh(invitation, monkeypatch, capsys, separator):
    invite, home = invitation
    with invite.open("a") as stream:
        stream.write(f'AGENTIHOOKS_BUS_URL="nats://bus.example.test{separator}INJECTED=value"\n')
    monkeypatch.setattr(cli, "_post", lambda *args: pytest.fail("invalid invite reached hub"))
    assert cli.main(["join", str(invite)]) == 1
    assert capsys.readouterr().err == "hive join refused: invite settings must each fit on one line\n"
    assert not (home / auth.ENV_FILE).exists()


def test_an_invite_cannot_send_its_credential_over_remote_plain_http(invitation, capsys):
    invite, home = invitation
    invite.write_text(invite.read_text().replace("https://hub.example.test", "http://hub.example.test"))
    assert cli.main(["join", str(invite)]) == 1
    assert "must be https" in capsys.readouterr().err
    assert not (home / auth.ENV_FILE).exists()


def test_connection_settings_survive_a_later_refresh(invitation, monkeypatch):
    invite, home = invitation
    monkeypatch.delenv("AGENTIHOOKS_HIVE_URL")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", raising=False)
    monkeypatch.setattr(
        cli,
        "_post",
        lambda *args: {
            "id": "fixture-member",
            "redis_url": "redis://fresh.example.test/0",
        },
    )
    assert cli.main(["join", str(invite)]) == 0
    assert cli.main(["refresh"]) == 0
    saved = dotenv_values(home / auth.ENV_FILE)
    assert saved["AGENTIHOOKS_BUS"] == "nats"
    assert saved["AGENTIHOOKS_BUS_URL"] == "nats://bus.example.test:4222"
    assert saved["AGENTIHOOKS_SWARM_URL"] == "https://ledger.example.test"
    assert saved["AGENTIHOOKS_DEPLOYMENT"] == "distributed"


@pytest.mark.feature("hive-invite-openbao-access")
def test_a_joined_member_holds_the_openbao_address_and_token_of_its_invite(
    invitation: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    invite, home = invitation
    with invite.open("a") as stream:
        stream.write(f"{openbao_kv.URL_ENV}=https://bao.example.test\n{openbao_kv.TOKEN_ENV}=scoped-hive-token\n")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_URL")
    monkeypatch.delenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", raising=False)
    monkeypatch.setattr(
        cli, "_post", lambda *args: {"id": "fixture-member", "redis_url": "redis://fresh.example.test/0"}
    )
    assert cli.main(["join", str(invite)]) == 0
    joined = dotenv_values(home / auth.ENV_FILE)
    assert joined[openbao_kv.URL_ENV] == "https://bao.example.test"
    assert joined[openbao_kv.TOKEN_ENV] == "scoped-hive-token"
    assert cli.main(["refresh"]) == 0
    refreshed = dotenv_values(home / auth.ENV_FILE)
    assert refreshed[openbao_kv.URL_ENV] == "https://bao.example.test"
    assert refreshed[openbao_kv.TOKEN_ENV] == "scoped-hive-token"


def test_an_invite_that_names_a_deployment_mode_keeps_it(invitation, monkeypatch):
    invite, home = invitation
    with invite.open("a") as stream:
        stream.write("AGENTIHOOKS_DEPLOYMENT=compose\n")
    monkeypatch.setattr(
        cli, "_post", lambda *args: {"id": "fixture-member", "redis_url": "redis://fresh.example.test/0"}
    )
    assert cli.main(["join", str(invite)]) == 0
    assert dotenv_values(home / auth.ENV_FILE)["AGENTIHOOKS_DEPLOYMENT"] == "compose"


def test_a_joined_machine_counts_as_the_member_without_its_own_mode(
    invitation: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events.config import names_redis
    from scripts.hive import scope

    invite, home = invitation
    monkeypatch.setattr(
        cli, "_post", lambda *args: {"id": "fixture-member", "redis_url": "redis://fresh.example.test/0"}
    )
    assert cli.main(["join", str(invite)]) == 0
    saved = {name: value or "" for name, value in dotenv_values(home / auth.ENV_FILE).items()}
    assert scope.member(saved) == "fixture-member" and not names_redis(saved)


def test_an_older_invite_without_bus_settings_still_joins(invitation, monkeypatch):
    invite, home = invitation
    invite.write_text(
        "\n".join(line for line in invite.read_text().splitlines() if line.startswith("AGENTIHOOKS_HIVE_"))
    )
    monkeypatch.setattr(
        cli, "_post", lambda *args: {"id": "fixture-member", "redis_url": "redis://fresh.example.test/0"}
    )
    assert cli.main(["join", str(invite)]) == 0
    assert "AGENTIHOOKS_BUS" not in dotenv_values(home / auth.ENV_FILE)


def test_join_help_names_the_single_invite_file(capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["join", "--help"])
    assert exited.value.code == 0
    assert "private member invite file shared with Kubernetes workers" in capsys.readouterr().out
    command = next(action for action in cli._parser()._actions if action.dest == "command")
    assert command.choices["join"]._actions[1].help == "private member invite file shared with Kubernetes workers"
    assert next(choice.help for choice in command._choices_actions if choice.dest == "join") == (
        "Join this host with one invite file from hive invite"
    )


def test_join_keeps_invite_values_literal(invitation, monkeypatch):
    invite, home = invitation
    invite.write_text(invite.read_text().replace("fixture-invite", "${INVITE_REFERENCE}"))
    monkeypatch.setenv("INVITE_REFERENCE", "a different credential")
    seen = []

    def refresh(url, path, body, action, environ):
        seen.append(body)
        return {"id": "fixture-member", "redis_url": "redis://fresh.example.test/0"}

    monkeypatch.setattr(cli, "_post", refresh)
    assert cli.main(["join", str(invite)]) == 0
    assert seen == [{"ledger_credential": "${INVITE_REFERENCE}"}]
    assert (
        dotenv_values(home / auth.ENV_FILE, interpolate=False)["AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL"]
        == "${INVITE_REFERENCE}"
    )


def test_join_places_the_ca_delivered_by_the_hub(invitation, monkeypatch):
    invite, home = invitation
    monkeypatch.setattr(
        cli,
        "_post",
        lambda *args: {
            "id": "fixture-member",
            "redis_url": "redis://fresh.example.test/0",
            "ledger_ca": "delivered CA",
        },
    )
    placed = []
    monkeypatch.setattr(cli.ledger_ca, "place", lambda *args: placed.append(args))
    assert cli.main(["join", str(invite)]) == 0
    assert len(placed) == 1
    assert placed[0][:2] == (home, "delivered CA")
    assert placed[0][2] is os.environ


@pytest.mark.feature("member-hive-session-deployment")
@pytest.mark.parametrize("newline", ["", "\n"])
def test_a_fresh_herdr_session_loads_the_member_deployment_after_daemon_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newline: str
) -> None:
    import subprocess
    import sys
    from typing import NoReturn

    from scripts.hive import daemon, join

    home = tmp_path / "member"
    member = "fixture-member"
    url = "redis://member.example.test/0"
    original = f"AGENTIHOOKS_HIVE_ID={member}\nAGENTIHOOKS_HIVE_REDIS_URL={url}{newline}"
    path = auth.write_private(home / auth.ENV_FILE, original)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
    monkeypatch.setenv("SWARM_HIVE_ID", "root")
    daemon._persist_deployment()
    assert path.read_text() == original
    monkeypatch.delenv("SWARM_HIVE_ID")
    monkeypatch.setattr(daemon, "fill_operator_env", lambda: None)
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)

    def connecting() -> NoReturn:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        daemon.run(connecting)
    assert path.read_text() == original.rstrip("\n") + "\nAGENTIHOOKS_DEPLOYMENT=distributed\n"
    assert path.stat().st_mode & 0o777 == 0o600
    modified = path.stat().st_mtime_ns
    assert not join.persist_deployment(home)
    assert path.stat().st_mtime_ns == modified
    command = (
        "import os; import hooks.config; from scripts.swarm import store; from scripts.scheduler.core import bucket; "
        "print(os.environ['AGENTIHOOKS_DEPLOYMENT'], store.redis_url(os.environ), bucket())"
    )
    env = {"HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(home)}
    result = subprocess.check_output([sys.executable, "-c", command], env=env, text=True)
    assert result.strip() == f"distributed {url} scheduler-{member}"
    env["AGENTIHOOKS_DEPLOYMENT"] = "local"
    result = subprocess.check_output([sys.executable, "-c", command], env=env, text=True)
    assert result.split()[0] == "local"
    assert result.split()[-1] == "scheduler"


@pytest.mark.feature("member-hive-session-deployment")
@pytest.mark.parametrize(
    "saved",
    [
        "",
        "AGENTIHOOKS_HIVE_ID=root\n",
        "AGENTIHOOKS_HIVE_ID=\n",
        "AGENTIHOOKS_HIVE_ID=member\nAGENTIHOOKS_DEPLOYMENT=compose\n",
        "AGENTIHOOKS_HIVE_ID=member\nAGENTIHOOKS_DEPLOYMENT=local\n",
    ],
)
def test_deployment_migration_skips_root_and_explicit_modes(tmp_path: Path, saved: str) -> None:
    from scripts.hive import join

    path = tmp_path / auth.ENV_FILE
    assert not join.persist_deployment(tmp_path)
    assert not path.exists()
    path.write_text(saved + "AGENTIHOOKS_HIVE_REDIS_URL=redis://example.test/0\n")
    before = path.read_bytes()
    assert not join.persist_deployment(tmp_path)
    assert path.read_bytes() == before
