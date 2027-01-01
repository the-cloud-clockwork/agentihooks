"""Live check that the agents' browser starts with the certificate of the ledger's page trusted, and that one alone."""

import os
import sqlite3
import ssl
import tempfile
import threading
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOST = "localhost"
PAGE = b"the swarm page"
CERTIFICATES = "SELECT a11 FROM nssPublic WHERE a11 IS NOT NULL"


def named(name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])


def minted(name: x509.Name, key: ec.EllipticCurvePrivateKey, by: "Authority | None") -> x509.Certificate:
    """A certificate of two days for this name, an authority of its own where nobody signs it."""
    now, day = datetime.now(UTC), timedelta(days=1)
    usage = x509.SubjectAlternativeName([x509.DNSName(HOST)]) if by else x509.BasicConstraints(True, None)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(by.certificate.subject if by else name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - day)
        .not_valid_after(now + day)
        .add_extension(usage, critical=not by)
        .sign(by.key if by else key, hashes.SHA256())
    )


@dataclass(frozen=True)
class Authority:
    key: ec.EllipticCurvePrivateKey
    certificate: x509.Certificate

    @property
    def pem(self) -> str:
        return self.certificate.public_bytes(serialization.Encoding.PEM).decode()


def authority(name: str) -> Authority:
    key = ec.generate_private_key(ec.SECP384R1())
    return Authority(key, minted(named(name), key, None))


class Page(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def page(signer: Authority, folder: Path) -> Generator[str]:
    """The https address of a page whose certificate this authority signed for HOST."""
    key = ec.generate_private_key(ec.SECP384R1())
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    held = folder / f"{x509.random_serial_number()}.pem"
    held.write_bytes(private + minted(named(HOST), key, signer).public_bytes(serialization.Encoding.PEM))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(held)
    with ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"https://{HOST}:{server.server_port}"
        finally:
            server.shutdown()


def program(out: Path, browser: str) -> str:
    """The program the browser server of the agents starts for this browser."""
    from scripts.profiles import browser as server

    args = server.parameters(out, browser).args
    return args[args.index("--executable-path") + 1]


def trusted(start: str) -> list[bytes]:
    """The certificates in the store of the browser this program starts."""
    store = Path(start).parent / ".pki" / "nssdb" / "cert9.db"
    if not store.is_file():
        return []
    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as database:
        return [found for (found,) in database.execute(CERTIFICATES)]


def house(home: Path, address: str) -> dict[str, str]:
    """The settings of a machine whose ledger is at this address and whose kept authority is in this folder."""
    return {
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_HOSTED_LEDGER_URL": address,
        "AGENTIHOOKS_HIVE_LAN_LEDGER_URL": "",
        "AGENTIHOOKS_BUS_URL": "",
        "AGENTIHOOKS_SWARM_DATABASE_URL": "",
        "LEDGER_CA_PEM": "",
        "LEDGER_CA_FILE": "",
    }


def outside(folder: Path, public: Authority, address: str) -> dict[str, str]:
    """The settings of a session whose ledger address is a public page, signed by an authority every machine trusts."""
    known = folder / "public-authorities.pem"
    known.write_text(public.pem)
    return {"AGENTIHOOKS_HOSTED_LEDGER_URL": address, "SSL_CERT_FILE": str(known)}


def port_of(address: str) -> int:
    return int(address.rpartition(":")[2])


def certificate(address: str) -> bytes:
    """The certificate the page at this address serves."""
    return ssl.PEM_cert_to_DER_cert(ssl.get_server_certificate(("127.0.0.1", port_of(address))))


def holds() -> bool:
    """Whether the house certificate is the only one trusted, also for a session whose ledger address is the public
    page, and none is without a kept authority."""
    from scripts.profiles import ledger_trust

    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder)
        browser, ledger, public = str(home / "chromium"), authority("ledger"), authority("public")
        with (
            page(ledger, home) as address,
            page(public, home) as public_page,
            patch.dict(os.environ, house(home, address)),
            patch.object(ledger_trust, "PORT", port_of(address)),
        ):
            plain = program(home, browser)
            (home / "ledger-ca.pem").write_text(ledger.pem)
            inside = trusted(program(home, browser))
            os.environ.update(outside(home, public, public_page), AGENTIHOOKS_BUS_URL=f"nats://{HOST}:4222")
            return plain == browser and inside == trusted(program(home, browser)) == [certificate(address)]
