import io
import json
import urllib.error
import urllib.request

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger


@pytest.mark.feature("service-pod-served-checks-read")
def test_the_served_option_reads_the_configured_service_instead_of_local_names(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[str, float]] = []

    def read(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        asked.append((request.full_url, timeout))
        return io.BytesIO(json.dumps({"data": ["served-z", "served-a"]}).encode())

    monkeypatch.setattr(ledger, "BASE", "https://ledger.test/")
    monkeypatch.setattr(ledger.ledger_link, "urlopen", read)
    monkeypatch.setattr(fresh_proof, "CHECKS", {"local-only": lambda: True})
    args = ledger.build_parser().parse_args(["--slug", "s", "--as", "engineer", "fresh-checks", "--served"])

    args.handler(args)

    assert capsys.readouterr().out.splitlines() == ["served-a", "served-z"]
    assert asked == [("https://ledger.test/api/v1/fresh-checks", ledger.REQUEST_TIMEOUT)]


@pytest.mark.parametrize("reply", [urllib.error.URLError("offline"), b"invalid", b'{"data":false}', b'{"data":[23]}'])
@pytest.mark.feature("service-pod-served-checks-read")
def test_a_failed_served_read_never_substitutes_local_names(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], reply: bytes | OSError
) -> None:
    def read(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        if isinstance(reply, OSError):
            raise reply
        return io.BytesIO(reply)

    monkeypatch.setattr(ledger, "BASE", "https://ledger.test")
    monkeypatch.setattr(ledger.ledger_link, "urlopen", read)
    monkeypatch.setattr(fresh_proof, "CHECKS", {"local-only": lambda: True})
    args = ledger.build_parser().parse_args(["--slug", "s", "--as", "engineer", "fresh-checks", "--served"])

    with pytest.raises(SystemExit, match="served fresh checks could not be read"):
        args.handler(args)

    assert capsys.readouterr().out == ""


@pytest.mark.feature("service-pod-served-checks-read")
def test_the_default_still_prints_the_local_registry_without_a_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ledger.ledger_link, "urlopen", pytest.fail)
    monkeypatch.setattr(fresh_proof, "CHECKS", {"local-z": lambda: True, "local-a": lambda: True})
    args = ledger.build_parser().parse_args(["--slug", "s", "--as", "engineer", "fresh-checks"])

    args.handler(args)

    assert capsys.readouterr().out.splitlines() == ["local-a", "local-z"]
