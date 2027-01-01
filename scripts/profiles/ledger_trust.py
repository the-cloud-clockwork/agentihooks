"""The trust the agents' browser has in the ledger page: the one certificate the ledger serves, and no authority.

Chromium takes extra trust on Linux only from the certificate store in its HOME. So the browser gets a HOME of its own
whose store trusts that certificate alone, and the store the user's own browser reads stays as it is. Another
certificate of the same authority stays refused.
"""

import contextlib
import ctypes
import hashlib
import os
import shlex
import shutil
import socket
import ssl
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from scripts.swarm_ledger import ledger_link

WAIT_S = 2
PORT = 8765
HOUSE_LEDGER = "AGENTIHOOKS_HIVE_LAN_LEDGER_URL"
HOUSE_SERVICES = ("AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_SWARM_DATABASE_URL")
TRUSTED_SITE = 0b11
LAUNCHER = """#!/bin/sh
export XDG_CACHE_HOME="${{XDG_CACHE_HOME:-$HOME/.cache}}"
export XDG_CONFIG_HOME="${{XDG_CONFIG_HOME:-$HOME/.config}}"
export XDG_DATA_HOME="${{XDG_DATA_HOME:-$HOME/.local/share}}"
export HOME={home}
exec {browser} "$@"
"""


class Item(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("data", ctypes.c_char_p), ("len", ctypes.c_uint)]


class Trust(ctypes.Structure):
    _fields_ = [("ssl", ctypes.c_uint), ("email", ctypes.c_uint), ("signing", ctypes.c_uint)]


def _authority() -> ssl.SSLContext | None:
    """A context that trusts the kept authority and no public one. The kept file may be a bundle with the public ones,
    so those of this machine are left out, unless that leaves none."""
    pem, file = os.environ.get(ledger_link.CA_ENV, "").strip(), ledger_link.ca_file()
    if not pem and not file.is_file():
        return None
    kept = ssl.create_default_context(cadata=pem) if pem else ssl.create_default_context(cafile=str(file))
    public = set(ssl.create_default_context().get_ca_certs(binary_form=True))
    own = [found for found in kept.get_ca_certs(binary_form=True) if found not in public]
    return ssl.create_default_context(cadata=b"".join(own)) if own else kept


def _page(address: str) -> list[tuple[str, int]]:
    with contextlib.suppress(ValueError):
        page = urlsplit(address)
        if page.scheme == "https" and page.hostname:
            return [(page.hostname, page.port or 443)]
    return []


def _addresses() -> list[tuple[str, int]]:
    """Where the ledger may serve the kept authority's certificate: the house address this machine's settings name,
    then the session's own ledger address, which can be the public page."""
    services = []
    for name in HOUSE_SERVICES:
        with contextlib.suppress(ValueError):
            if host := urlsplit(os.environ.get(name, "")).hostname:
                services.append((host, PORT))
    return list(dict.fromkeys([*_page(os.environ.get(HOUSE_LEDGER, "")), *services, *_page(ledger_link.base())]))


def served() -> bytes | None:
    """The certificate the ledger serves, from the first address where the kept authority and the host name vouch for
    it."""
    authority = _authority()
    if authority is None:
        return None
    refused = []
    for host, port in _addresses():
        try:
            with (
                socket.create_connection((host, port), WAIT_S) as link,
                authority.wrap_socket(link, server_hostname=host) as secure,
            ):
                return secure.getpeercert(binary_form=True)
        except (OSError, ValueError) as exc:
            refused.append(str(exc))
    if refused:
        raise OSError("; ".join(refused))
    return None


def _library() -> ctypes.CDLL:
    nss, pointer = ctypes.CDLL("libnss3.so"), ctypes.c_void_p
    for name, result, arguments in (
        ("NSS_InitReadWrite", ctypes.c_int, [ctypes.c_char_p]),
        ("NSS_Shutdown", ctypes.c_int, []),
        ("PK11_GetInternalKeySlot", pointer, []),
        ("PK11_FreeSlot", None, [pointer]),
        ("PK11_InitPin", ctypes.c_int, [pointer, ctypes.c_char_p, ctypes.c_char_p]),
        ("PK11_ImportCert", ctypes.c_int, [pointer, pointer, ctypes.c_ulong, ctypes.c_char_p, ctypes.c_int]),
        ("CERT_GetDefaultCertDB", pointer, []),
        (
            "CERT_NewTempCertificate",
            pointer,
            [pointer, ctypes.POINTER(Item), ctypes.c_char_p, ctypes.c_int, ctypes.c_int],
        ),
        ("CERT_ChangeCertTrust", ctypes.c_int, [pointer, pointer, ctypes.POINTER(Trust)]),
        ("CERT_DestroyCertificate", None, [pointer]),
    ):
        function = getattr(nss, name)
        function.restype, function.argtypes = result, arguments
    return nss


def _done(status: int, step: str) -> None:
    if status != 0:
        raise OSError(f"the browser's certificate store failed to {step}")


def write_store(folder: Path, certificate: bytes) -> None:
    """Write a certificate store that trusts this certificate for its own names."""
    nss = _library()
    folder.mkdir(parents=True)
    _done(nss.NSS_InitReadWrite(f"sql:{folder}".encode()), "open")
    try:
        database, slot = nss.CERT_GetDefaultCertDB(), nss.PK11_GetInternalKeySlot()
        item = Item(0, certificate, len(certificate))
        held = nss.CERT_NewTempCertificate(database, ctypes.byref(item), None, 0, 1)
        try:
            _done(0 if slot and held else 1, "read the certificate")
            _done(nss.PK11_InitPin(slot, None, b""), "start")
            _done(nss.PK11_ImportCert(slot, held, 0, b"ledger", 0), "keep the certificate")
            _done(nss.CERT_ChangeCertTrust(database, held, ctypes.byref(Trust(TRUSTED_SITE, 0, 0))), "trust it")
        finally:
            if held:
                nss.CERT_DestroyCertificate(held)
            if slot:
                nss.PK11_FreeSlot(slot)
    finally:
        closed = nss.NSS_Shutdown()
    _done(closed, "close")


def _kept(certificate: bytes, browser: str) -> Path:
    home = Path.home() / ".agentihooks" / "browser" / "trust"
    home /= hashlib.sha256(certificate + browser.encode()).hexdigest()
    start = home / "chromium"
    if start.is_file():
        return start
    home.parent.mkdir(parents=True, exist_ok=True)
    made = Path(tempfile.mkdtemp(dir=home.parent))
    try:
        write_store(made / ".pki" / "nssdb", certificate)
        script = made / start.name
        script.write_text(LAUNCHER.format(home=shlex.quote(str(home)), browser=shlex.quote(browser)))
        script.chmod(0o700)
        try:
            made.rename(home)
        except OSError:
            if not start.is_file():
                raise
    finally:
        shutil.rmtree(made, ignore_errors=True)
    return start


def launcher(browser: str) -> str:
    """The program that starts this browser with the ledger's certificate trusted, or the browser itself off
    Linux and where no authority is kept, the ledger does not answer over https or the store cannot be written."""
    if sys.platform != "linux":
        return browser
    try:
        certificate = served()
        return browser if certificate is None else str(_kept(certificate, browser))
    except (AttributeError, OSError, ValueError, SystemExit) as exc:
        print(f"browser: the ledger's certificate is not trusted: {exc}", file=sys.stderr)
        return browser
