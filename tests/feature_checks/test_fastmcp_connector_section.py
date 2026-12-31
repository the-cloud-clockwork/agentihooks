import shutil
from pathlib import Path

import pytest

from hooks.connectors import discovery
from scripts.feature_checks import fastmcp_connector_section
from scripts.profiles import sidecar
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "fastmcp-connector-section"
PLACEHOLDER = (
    "Use the connector scaffold; request-scoped identity and unattended decline. Detailed policy is filled by t6.5."
)


def package(tmp_path: Path) -> Path:
    copy = tmp_path / "package"
    shutil.copytree(sidecar.PACKAGE, copy, ignore=shutil.ignore_patterns("__pycache__"))
    return copy


def rewritten(root: Path, body: str) -> None:
    manifesto = root / "manifestos" / "FASTMCP-MANIFESTO.md"
    before, rest = manifesto.read_text().split("## 13. Connectors\n", 1)
    after = rest[rest.index("\n## 14.") :]
    manifesto.write_text(f"{before}## 13. Connectors\n{body}\n{after}")


@pytest.mark.feature("connector-documentation")
def test_the_registered_check_reads_the_shipped_section() -> None:
    assert fresh_proof.CHECKS[CHECK] is fastmcp_connector_section.read
    assert fresh_proof._observe(CHECK) is True


@pytest.mark.feature("connector-documentation")
@pytest.mark.parametrize(
    "body",
    [
        "",
        PLACEHOLDER,
        "Implement `Connector` of `hooks.connectors.contract`.",
        "Implement `Connector`; discover `agentihooks.connectors` entry points.",
        "Implement `hooks.connectors.contract`; discover `agentihooks.connectors` entry points.",
    ],
)
def test_the_check_refuses_a_section_that_does_not_name_the_contract(tmp_path: Path, body: str) -> None:
    root = package(tmp_path)
    assert fastmcp_connector_section.read(root) is True

    rewritten(root, body)

    assert fastmcp_connector_section.read(root) is False


@pytest.mark.feature("connector-documentation")
def test_a_manifesto_without_the_section_gets_no_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = package(tmp_path)
    manifesto = root / "manifestos" / "FASTMCP-MANIFESTO.md"
    manifesto.write_text(manifesto.read_text().replace("## 13. Connectors", "Connectors"))
    monkeypatch.setattr(sidecar, "PACKAGE", root)

    assert fresh_proof._observe(CHECK) is False


@pytest.mark.feature("connector-documentation")
def test_the_check_refuses_a_section_that_names_what_the_code_no_longer_has(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(discovery, "GROUP", "agentihooks.renamed")

    assert fastmcp_connector_section.read() is False
