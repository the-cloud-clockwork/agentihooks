import subprocess
import sys
from pathlib import Path

import pytest

from scripts.swarm_ledger import ledger_link

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger"


def test_shared_link_ignores_an_inherited_proof_port(monkeypatch):
    monkeypatch.setenv("LEDGER_DIR", str(Path.home() / "development-ledger"))
    monkeypatch.setenv("LEDGER_PORT", "8883")
    assert ledger_link.page_url("rig-grade-swarm") == "http://127.0.0.1:8765/rig-grade-swarm"


def test_shared_server_ignores_an_inherited_proof_port(monkeypatch):
    monkeypatch.setenv("LEDGER_DIR", str(Path.home() / "development-ledger"))
    monkeypatch.setenv("LEDGER_PORT", "8883")
    result = subprocess.run(
        [sys.executable, "-c", "import ledger_server; print(ledger_server.BASE)"],
        cwd=SCRIPTS,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "http://127.0.0.1:8765"


def test_proof_links_keep_the_explicit_spare_port(monkeypatch, tmp_path):
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("LEDGER_PORT", "8883")
    assert ledger_link.page_url("proof") == "http://127.0.0.1:8883/proof"


@pytest.mark.feature("adopted-ledger-front-and-read-port")
def test_the_shared_server_keeps_its_address_and_admits_its_read_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEDGER_DIR", str(Path.home() / "development-ledger"))
    monkeypatch.setenv("LEDGER_HOST", "127.0.0.1")
    monkeypatch.delenv("SWARM_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("SWARM_PUBLIC_URL", raising=False)
    monkeypatch.delenv("LEDGER_READ_PORT", raising=False)
    assert ledger_link.allowed_hosts() == {"127.0.0.1:8765", "localhost:8765"}
    given = {"LEDGER_DIR": str(Path.home() / "development-ledger"), "LEDGER_READ_PORT": "28765"}
    assert ledger_link.allowed_hosts(given) == {
        "127.0.0.1:8765",
        "localhost:8765",
        "127.0.0.1:28765",
        "localhost:28765",
    }
    monkeypatch.setenv("LEDGER_READ_PORT", "18765")
    assert ledger_link.address() == ("127.0.0.1", 8765)
    assert ledger_link.allowed_hosts() == {"127.0.0.1:8765", "localhost:8765", "127.0.0.1:18765", "localhost:18765"}
    assert ledger_link.page_url("rig-grade-swarm") == "http://127.0.0.1:8765/rig-grade-swarm"
