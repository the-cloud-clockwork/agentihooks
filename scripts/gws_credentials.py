"""Deliver the operator's gws sign in from OpenBao into the gws config folder and check that gws reads it as signed in."""

import argparse
import base64
import binascii
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from scripts import openbao_kv

RECORD = "gws"
FIELDS = ("client_secret", "encryption_key", "credentials_enc_b64")
NAMES = ("client_secret.json", ".encryption_key", "credentials.enc")
FILES = dict(zip(FIELDS, NAMES, strict=True))
ENCODED = FIELDS[2]
STATUS = ["gws", "auth", "status"]
STATUS_TIMEOUT_S = 30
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
