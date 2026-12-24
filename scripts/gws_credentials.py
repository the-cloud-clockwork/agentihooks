"""The operator's gws sign in from OpenBao: written to the gws config folder and checked there, or opened in memory for
the holder of a master session."""

import argparse
import base64
import binascii
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts import openbao_kv

RECORD = "gws"
FIELDS = ("client_secret", "encryption_key", "credentials_enc_b64")
NAMES = ("client_secret.json", ".encryption_key", "credentials.enc")
FILES = dict(zip(FIELDS, NAMES, strict=True))
ENCODED = FIELDS[2]
STATUS = ["gws", "auth", "status"]
STATUS_TIMEOUT_S = 30
SHARED = (*NAMES, "credentials.json", "token_cache.json", "sa_token_cache.json")
PROGRAM = Path("/usr/local/libexec/gws")
TOKEN_ENV = "GOOGLE_WORKSPACE_CLI_TOKEN"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REFRESH_TIMEOUT_S = 20
NONCE_BYTES = 12
NO_JSON = "gws: gws auth status printed no JSON object"


def folder(home: Path) -> Path:
    """The default gws config folder under a home."""
    return home / ".config" / "gws"


def contents(record: Mapping[str, str]) -> dict[str, bytes]:
    """The gws files a record holds, by file name; raises ValueError naming what is wrong."""
    missing = sorted(field for field in FIELDS if not record.get(field))
    if missing:
        raise ValueError(f"gws: the OpenBao record {RECORD} lacks {', '.join(missing)}")
    try:
        encrypted = base64.b64decode(record[ENCODED], validate=True)
    except binascii.Error:
        raise ValueError(f"gws: the OpenBao record {RECORD} holds a {ENCODED} that is not base64") from None
    return {name: encrypted if field == ENCODED else record[field].encode() for field, name in FILES.items()}


def access_token(record: Mapping[str, str]) -> str:
    """A short lived Google access token of the sign in a record holds, opened and refreshed in memory only."""
    files = contents(record)
    encrypted = files[FILES[ENCODED]]
    try:
        key = base64.b64decode(files[".encryption_key"].strip(), validate=True)
        opened = json.loads(AESGCM(key).decrypt(encrypted[:NONCE_BYTES], encrypted[NONCE_BYTES:], None))
        form = {name: opened[name] for name in ("client_id", "client_secret", "refresh_token")}
    except (InvalidTag, KeyError, TypeError, ValueError):
        raise ValueError(f"gws: the OpenBao record {RECORD} holds no sign in its key opens") from None
    data = urllib.parse.urlencode({**form, "grant_type": "refresh_token"}).encode()
    try:
        with urllib.request.urlopen(TOKEN_URL, data=data, timeout=REFRESH_TIMEOUT_S) as answer:
            return json.loads(answer.read())["access_token"]
    except urllib.error.HTTPError as exc:
        raise ValueError(f"gws: Google refused the sign in with HTTP {exc.code}") from None
    except (OSError, KeyError, ValueError) as exc:
        raise ValueError(f"gws: Google gave no access token ({type(exc).__name__})") from None


def remove(home: Path) -> None:
    """Delete the shared sign in and its token caches from the gws config folder."""
    for name in SHARED:
        for path in (folder(home) / name, folder(home) / f"{name}.next"):
            path.unlink(missing_ok=True)


def write(target: Path, files: Mapping[str, bytes]) -> None:
    """Write each file owner only through a sibling temp file and a rename, in an owner only folder."""
    target.mkdir(parents=True, exist_ok=True)
    target.chmod(0o700)
    for name, data in files.items():
        temp = target / f"{name}.next"
        temp.unlink(missing_ok=True)
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT, 0o600)
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        temp.replace(target / name)


def install(environ: Mapping[str, str], home: Path) -> str:
    """Write the gws files from the OpenBao record gws; empty when delivered, otherwise why not."""
    bao = openbao_kv.from_env(environ)  # pyright: ignore[reportUnknownMemberType]
    if bao is None:
        return "gws: OpenBao is not configured, so no credentials were delivered"
    try:
        record, _ = openbao_kv.read(bao, RECORD)
    except openbao_kv.OpenBaoError as exc:
        return f"gws: reading the OpenBao record {RECORD} failed: {exc}"
    try:
        files = contents(record)
    except ValueError as exc:
        return str(exc)
    write(folder(home), files)
    return ""


def status(argv: list[str]) -> str:
    """The standard output of one gws command."""
    return subprocess.run(argv, capture_output=True, text=True, timeout=STATUS_TIMEOUT_S, check=False).stdout


def check(run: Callable[[list[str]], str]) -> str:
    """Empty when gws auth status reads token_valid true, otherwise why not."""
    try:
        output = run(STATUS)
    except FileNotFoundError:
        return "gws: gws is not installed"
    except subprocess.TimeoutExpired:
        return "gws: gws auth status timed out"
    try:
        found = json.loads(output)
    except json.JSONDecodeError:
        return NO_JSON
    if not isinstance(found, dict):
        return NO_JSON
    fields: dict[str, object] = found  # pyright: ignore[reportUnknownVariableType]
    if fields.get("token_valid") is not True:
        return "gws: gws auth status does not read token_valid true"
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks gws", description=__doc__)
    parser.add_argument("action", choices=["install", "check"])
    action = parser.parse_args(argv).action
    if action == "install":
        problem = install(os.environ, Path.home())
        done = f"gws: installed {', '.join(NAMES)} in {folder(Path.home())}"
    else:
        problem = check(status)
        done = "gws: signed in"
    if problem:
        print(problem, file=sys.stderr)
        return 1
    print(done)
    return 0
