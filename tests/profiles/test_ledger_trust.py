import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from scripts.feature_checks import browser_trust
from scripts.profiles import browser, ledger_trust
from scripts.swarm import fresh_proof
from tests.swarm_ledger import chrome

if TYPE_CHECKING:
    from playwright.sync_api import Playwright

CHROMIUM = "/browser/chromium"
REFUSED = "ERR_CERT_AUTHORITY_INVALID"


@pytest.fixture
def ledger() -> browser_trust.Authority:
    return browser_trust.authority("ledger")


@pytest.fixture
def address(ledger: browser_trust.Authority, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The house address of a ledger whose authority the install keeps in the home of the machine."""
    with browser_trust.page(ledger, tmp_path) as found:
        for name, value in browser_trust.house(Path.home(), found).items():
            monkeypatch.setenv(name, value)
        (Path.home() / "ledger-ca.pem").write_text(ledger.pem)
        yield found


@pytest.fixture
def playwright() -> Iterator["Playwright"]:
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as found:
        if not Path(found.chromium.executable_path).is_file():
            pytest.skip("no chromium")
        yield found


def opened(playwright: "Playwright", tmp_path: Path, *addresses: str) -> list[str]:
    """What the browser the agents' server starts shows at each address: the page's text or the refusal."""
    from playwright.sync_api import Error

    start = browser_trust.program(tmp_path, playwright.chromium.executable_path)
    chromium, shown = chrome.launch(playwright, start), []
    try:
        for address in addresses:
            page = chromium.new_page()
            try:
                page.goto(address)
                shown.append(page.inner_text("body"))
            except Error as error:
                shown.append(REFUSED if REFUSED in error.message else error.message)
    finally:
        chromium.close()
    return shown


@pytest.mark.browser
def test_the_browser_opens_the_ledger_page_and_refuses_every_other_certificate(
    playwright: "Playwright", ledger: browser_trust.Authority, address: str, tmp_path: Path
) -> None:
    with (
        browser_trust.page(ledger, tmp_path) as same_authority,
        browser_trust.page(browser_trust.authority("foreign"), tmp_path) as foreign,
    ):
        shown = opened(playwright, tmp_path, address, same_authority, foreign)
    assert shown == [browser_trust.PAGE.decode(), REFUSED, REFUSED]


@pytest.mark.browser
def test_without_the_kept_authority_the_browser_refuses_the_ledger_page(
    playwright: "Playwright", address: str, tmp_path: Path
) -> None:
    (Path.home() / "ledger-ca.pem").unlink()
    assert opened(playwright, tmp_path, address) == [REFUSED]


@pytest.mark.feature("agent-browser-ledger-trust")
def test_the_trust_leaves_the_store_of_the_user_alone_and_is_kept_for_the_next_start(
    address: str, tmp_path: Path
) -> None:
    own = Path.home() / ".pki" / "nssdb"
    own.mkdir(parents=True)
    start = browser_trust.program(tmp_path, CHROMIUM)
    written = Path(start).stat().st_mtime_ns
    assert len(browser_trust.trusted(start)) == 1
    assert browser_trust.program(tmp_path, CHROMIUM) == start
    assert Path(start).stat().st_mtime_ns == written
    assert [path.name for path in Path(start).parent.parent.iterdir()] == [Path(start).parent.name]
    assert list(own.iterdir()) == []
    assert not (Path.home() / ".local" / "share" / "pki").exists()


@pytest.mark.feature("agent-browser-ledger-trust")
def test_the_launcher_hands_its_arguments_on_and_moves_only_the_home(
    address: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", "/data of the user")
    shown = tmp_path / "a browser"
    shown.write_text('#!/bin/sh\nprintf "%s\\n" "$HOME" "$XDG_CACHE_HOME" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$@"\n')
    shown.chmod(0o700)
    start = browser_trust.program(tmp_path, str(shown))
    done = subprocess.run([start, "--headless", "two words"], capture_output=True, text=True, check=True, timeout=10)
    assert done.stdout.splitlines() == [
        str(Path(start).parent),
        f"{Path.home()}/.cache",
        f"{Path.home()}/.config",
        "/data of the user",
        "--headless",
        "two words",
    ]


@pytest.mark.parametrize("reason", ["foreign authority", "no answer", "plain http", "broken file"])
@pytest.mark.feature("agent-browser-ledger-trust")
def test_a_ledger_that_cannot_be_trusted_leaves_the_start_as_it_was(
    reason: str, address: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = Path.home() / "ledger-ca.pem"
    if reason == "foreign authority":
        kept.write_text(browser_trust.authority("foreign").pem)
    if reason == "no answer":
        monkeypatch.setenv("AGENTIHOOKS_HOSTED_LEDGER_URL", "https://localhost:1")
    if reason == "plain http":
        monkeypatch.setenv("AGENTIHOOKS_HOSTED_LEDGER_URL", address.replace("https", "http"))
    if reason == "broken file":
        kept.write_text("no certificate")
    assert browser_trust.program(tmp_path, CHROMIUM) == CHROMIUM
    assert not (Path.home() / ".agentihooks" / "browser" / "trust").exists()


@pytest.fixture
def public_page(address: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[browser_trust.Authority]:
    """The authority of the ledger's public page, which is the address of the session; the house page answers at the
    ledger port."""
    public = browser_trust.authority("public")
    with browser_trust.page(public, tmp_path) as found:
        for name, value in browser_trust.outside(tmp_path, public, found).items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("AGENTIHOOKS_HIVE_LAN_LEDGER_URL", "https://localhost:broken")
        monkeypatch.setattr(ledger_trust, "PORT", browser_trust.port_of(address))
        yield public


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("AGENTIHOOKS_HIVE_LAN_LEDGER_URL", "https://localhost:{port}"),
        ("AGENTIHOOKS_BUS_URL", "nats://localhost:4222,nats://other.invalid:4222"),
        ("AGENTIHOOKS_SWARM_DATABASE_URL", "postgresql://localhost:5432/ledger"),
    ],
)
@pytest.mark.feature("agent-browser-ledger-trust")
def test_a_session_on_the_public_page_trusts_the_certificate_of_the_house_address(
    setting: str,
    value: str,
    address: str,
    public_page: browser_trust.Authority,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(setting, value.format(port=browser_trust.port_of(address)))
    assert browser_trust.trusted(browser_trust.program(tmp_path, CHROMIUM)) == [browser_trust.certificate(address)]


@pytest.mark.feature("agent-browser-ledger-trust")
def test_a_machine_that_trusts_the_kept_authority_itself_still_trusts_the_house_certificate(
    address: str, ledger: browser_trust.Authority, public_page: browser_trust.Authority, tmp_path: Path
) -> None:
    both = public_page.pem + ledger.pem
    (Path.home() / "ledger-ca.pem").write_text(both)
    (tmp_path / "public-authorities.pem").write_text(both)
    with pytest.MonkeyPatch.context() as settings:
        settings.setenv("AGENTIHOOKS_BUS_URL", "nats://localhost:4222")
        start = browser_trust.program(tmp_path, CHROMIUM)
    assert browser_trust.trusted(start) == [browser_trust.certificate(address)]


@pytest.mark.parametrize("bundled", [False, True])
@pytest.mark.parametrize("house", ["nats://localhost:4222", "nats://[broken", ""])
@pytest.mark.feature("agent-browser-ledger-trust")
def test_a_certificate_only_a_public_authority_vouches_for_is_not_trusted(
    house: str,
    bundled: bool,
    public_page: browser_trust.Authority,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kept = browser_trust.authority("foreign").pem + (public_page.pem if bundled else "")
    (Path.home() / "ledger-ca.pem").write_text(kept)
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", house)
    assert browser_trust.program(tmp_path, CHROMIUM) == CHROMIUM
    shown = capsys.readouterr().err
    assert "the ledger's certificate is not trusted" in shown
    assert "broken" not in shown


@pytest.mark.feature("agent-browser-ledger-trust")
@pytest.mark.parametrize("library", ["absent", "without a call"])
def test_a_certificate_library_that_cannot_be_used_leaves_the_start_as_it_was(
    library: str, address: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def load(name: str) -> object:
        if library == "absent":
            raise OSError(f"{name}: cannot open shared object file")
        return object()

    monkeypatch.setattr("ctypes.CDLL", load)
    assert browser_trust.program(tmp_path, CHROMIUM) == CHROMIUM
    assert list((Path.home() / ".agentihooks" / "browser" / "trust").iterdir()) == []


@pytest.mark.feature("agent-browser-ledger-trust")
def test_two_sessions_that_start_together_share_the_store_of_the_first(
    address: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = ledger_trust.write_store
    first: list[str] = []

    def overtaken(folder: Path, certificate: bytes) -> None:
        monkeypatch.setattr(ledger_trust, "write_store", write)
        first.append(browser_trust.program(tmp_path, CHROMIUM))
        write(folder, certificate)

    monkeypatch.setattr(ledger_trust, "write_store", overtaken)
    start = browser_trust.program(tmp_path, CHROMIUM)
    assert [start] == first
    assert len(browser_trust.trusted(start)) == 1
    assert list(Path(start).parent.parent.iterdir()) == [Path(start).parent]


@pytest.mark.feature("agent-browser-ledger-trust")
def test_the_fresh_session_check_fails_without_the_trust(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["agent-browser-ledger-trust"]
    assert check is browser_trust.holds
    assert check()
    monkeypatch.setattr(ledger_trust, "launcher", lambda real: real)
    assert browser.parameters(Path("/out"), CHROMIUM).args[3] == CHROMIUM
    assert not check()
