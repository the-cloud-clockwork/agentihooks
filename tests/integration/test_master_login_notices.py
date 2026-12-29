"""A master login from a renewal that ends at a captcha to the one that is saved: the renewal command with a stand in
native claude, a stand in OpenBao server on this machine and made up keys. The mail sender is a stand in."""

import json
import os
import threading
from collections.abc import Iterator, Mapping
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from scripts import claude_login, master_login_browser, master_login_profiles, openbao_kv, openbao_step
from scripts import master_claude_login as login
from scripts.feature_checks.login_renewed import NATIVE
from scripts.master_login_browser import Outcome
from scripts.routing import login_notices
from tests.joined_server import JoinedServer
from tests.renewing_machine import renewing_machine  # noqa: F401
from tests.routing.test_login_notices import COMMAND, DAY_S, NOW, Fleet, fleet  # noqa: F401

pytestmark = pytest.mark.unit

TOKEN = "made-up-store-token"


class Vault:
    """The records of a key value store with its versions and its check and set."""

    def __init__(self) -> None:
        self.records: dict[str, tuple[dict[str, str], int]] = {}
        self.keeps = True

    def answer(self, path: str, token: str | None, body: bytes) -> tuple[int, dict[str, object]]:
        if token != TOKEN:
            return 403, {"errors": ["permission denied"]}
        name = path.partition("/v1/secret/data/")[2]
        data, version = self.records.get(name, ({}, 0))
        if not body:
            return (200 if version else 404), {"data": {"data": data, "metadata": {"version": version}}}
        asked = json.loads(body)
        if asked["options"]["cas"] != version:
            return 400, {"errors": ["check-and-set parameter did not match the current version"]}
        if self.keeps:
            self.records[name] = asked["data"], version + 1
        return 200, {"data": {"version": version + 1}}


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Iterator[Vault]:
    found = Vault()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"] or 0))
            status, answer = found.answer(self.path, self.headers["X-Vault-Token"], body)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        do_GET = do_POST

        def log_message(self, format: str, *args: object) -> None:
            return

    server = JoinedServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(openbao_kv.URL_ENV, f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, TOKEN)
    yield found
    server.shutdown()
    server.server_close()


def _native(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A native claude that signs slot 3 in for another 28 days once the page was clicked."""
    folder.mkdir()
    (folder / "claude").write_text(NATIVE.format(home=folder))
    (folder / "claude").chmod(0o700)
    grant = {
        "accessToken": "made-up-new-access",
        "refreshToken": "made-up-new-renewal",
        "refreshTokenExpiresAt": int((NOW + 28 * DAY_S) * 1000),
        "expiresAt": 2,
    }
    (folder / "grant").write_text(json.dumps({login.GRANT: grant}))
    (folder / "account").write_text(json.dumps({login.ACCOUNT: {"emailAddress": "n3@example.com"}}))
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    chrome = folder / "chrome"
    (chrome / "Default").mkdir(parents=True)
    (chrome / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"user_name": "n3@example.com", "name": "Synthetic"}}}})
    )
    monkeypatch.setattr(master_login_profiles, "_locations", lambda environ: [(chrome, "/bin/true")])
    selected = master_login_profiles.discover(os.environ)[0]
    master_login_profiles.completed(3, selected, "n3@example.com", os.environ)


def _renew() -> int:
    console = openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: False)
    return claude_login.main(["--master", "--renew", "--slot", "3"], dict(os.environ), console=console)


@pytest.mark.feature("master-login-stop-told")
def test_a_stopped_renewal_mails_only_once_no_login_is_left_and_a_saved_one_ends_it(
    fleet: Fleet,  # noqa: F811
    vault: Vault,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "native"
    _native(folder, monkeypatch)
    outcome = Outcome.CAPTCHA

    def click(link: str, account: str, environ: Mapping[str, str]) -> Outcome:
        if outcome is Outcome.SUCCESS:
            (folder / "clicked").touch()
        return outcome

    monkeypatch.setattr(master_login_browser, "authorize", click)
    store = openbao_kv.from_env(os.environ)
    assert store is not None
    fleet.stored(2)
    fleet.stored(3)
    login.note(login.root(3), login.home(3), "login")
    login.share_history(store)
    (login.root(3) / "history.json").unlink()

    assert _renew() == 1
    assert fleet.mails() == [] and len(fleet.items()) == 1

    for number in (2, 3):
        login.mark_failed(number)
    for _ in range(2):
        login_notices.check()
    [mail] = fleet.mails()
    assert "last signed in on 2026-12-25 12:00 UTC" in mail and f"{COMMAND} 3" in mail

    outcome, vault.keeps = Outcome.SUCCESS, False
    assert _renew() == 1
    out, err = capfd.readouterr()
    assert "not saved in OpenBao" in err and "signed in again" not in out
    assert login.creds(3) not in vault.records

    vault.keeps = True
    assert _renew() == 0
    out, err = capfd.readouterr()
    assert "saved in OpenBao, read back from its record" in out.splitlines()[-1]
    assert "made-up" not in out + err
    assert json.loads(vault.records[login.creds(3)][0]["grant"])["accessToken"] == "made-up-new-access"
    login_notices.check()
    assert "1 good" in fleet.line() and "0 stopped" in fleet.line()
    assert len(fleet.mails()) == 1
