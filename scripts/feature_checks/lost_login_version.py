"""Live check that a shared login history whose newest stored version is gone is read and written again, asked of the
installed code over a made up store that keeps every version. It reads no login and asks no service."""

import io
import json
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from scripts.master_login_history import Row

URL = "https://store.invalid"
SLOT = 1


class _Store:
    """One record with all its versions. ``race`` is what another machine writes just before the next write."""

    def __init__(self, kept: list[dict[str, str]], lost: int, race: list[dict[str, str]]) -> None:
        self.kept, self.lost, self.race = kept, lost, race

    def __call__(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        if request.get_method() == "POST":
            self.kept += self.race
            self.race = []
            body = json.loads(cast("bytes", request.data))
            if body["options"]["cas"] != len(self.kept):
                raise self._refused(400, "check-and-set parameter did not match the current version")
            self.kept.append(body["data"])
            return self._reply({"version": len(self.kept)})
        if "/metadata/" in request.full_url:
            versions: dict[str, dict[str, str]] = {str(number): {} for number in range(1, len(self.kept) + 1)}
            return self._reply({"current_version": len(self.kept), "versions": versions})
        number = int(request.full_url.partition("?version=")[2] or len(self.kept))
        if number == self.lost:
            raise self._refused(500, "could not find version data")
        return self._reply({"data": self.kept[number - 1], "metadata": {"version": number}})

    def _reply(self, data: dict[str, object]) -> io.BytesIO:
        return io.BytesIO(json.dumps({"data": data}).encode())

    def _refused(self, status: int, reason: str) -> urllib.error.HTTPError:
        body = io.BytesIO(json.dumps({"errors": [reason]}).encode())
        return urllib.error.HTTPError(URL, status, reason, Message(), body)


def _taken_up(raced: bool) -> bool:
    from scripts import master_login_history as history
    from scripts import openbao_kv

    def row(at: float, machine: str) -> "Row":
        return history.Row(at=at, machine=machine, event="refresh", why="", account="", sign_in_ends=0, access_ends=0)

    def held(*rows: "Row") -> dict[str, str]:
        return {history.ROWS: json.dumps(rows)}

    other, gone, second, new = row(1, "probe-two"), row(2, "probe-one"), row(3, "probe-two"), row(4, "probe-one")
    with TemporaryDirectory() as root:
        here, elsewhere = Path(root, "here"), Path(root, "elsewhere")
        history.add(here, gone)
        history.share(openbao_kv.OpenBao(URL, "probe", _Store([held()], 0, [])), here, SLOT)
        history.add(here, new)
        race = [held(other), held(other, second)] if raced else []
        store = openbao_kv.OpenBao(URL, "probe", _Store([held(other), held(other, gone)], 2, race))
        before = history.rows(elsewhere, SLOT, store)
        history.share(store, here, SLOT)
        after = history.rows(elsewhere, SLOT, store)
    return before == [other] and after == [other, gone, *([second] if raced else []), new]


def taken_up() -> bool:
    """Whether another machine reads the version before the lost one, a new row is written and read back with the row
    of the lost version, and the row of a second machine that repaired the record first is kept."""
    return _taken_up(raced=False) and _taken_up(raced=True)
