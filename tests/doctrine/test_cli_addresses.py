import json
from pathlib import Path
from urllib.parse import quote

import pytest

from hooks.mcp._library import LIBRARY
from scripts.doctrine import cli
from scripts.mcp_serving import doctrine as serving
from scripts.profiles import doctrine as store
from tests.mcp_homes import write_home


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = write_home(
        tmp_path / "home",
        {
            "CI-MANIFESTO#4.1": "## 4.1 Delivery\nROOT\n",
            "CI-MANIFESTO#4.1.1": "### 4.1.1 Children\nCHILD\n",
            "CI-MANIFESTO#4.2": "## 4.2 Review\nREVIEW\n",
            "shared/security": "# Security\nSECURITY\n",
            "profile/engineer/preamble": "# Engineer\nENGINEER\n",
            "rule/one": "# One rule\nRULE\n",
            "skill/build": "# Build\nBUILD\n",
            "python": "# Python\nPYTHON\n",
        },
    )
    index = root / store.DIR / store.INDEX
    record = json.loads(index.read_text())
    record["aliases"] = {"ci": "CI-MANIFESTO", "ci-manifesto": "CI-MANIFESTO"}
    index.write_text(json.dumps(record))
    return root


@pytest.mark.feature("doctrine-command-addresses")
@pytest.mark.parametrize(
    "name", ["CI-MANIFESTO#4.1", "ci.4.1", "ci#4.1", "CI Manifesto §4.1", "CI-MANIFESTO", "shared/security", "rule/one"]
)
def test_existing_names_keep_their_text(home: Path, capsys: pytest.CaptureFixture[str], name: str) -> None:
    assert cli.main(["read", name, "--home", str(home)]) == 0
    assert capsys.readouterr().out == store.read(home, name)


@pytest.mark.feature("doctrine-command-addresses")
@pytest.mark.parametrize(
    "address",
    [
        "doctrine://ci/4.1",
        "doctrine://ci/4.1.1",
        "doctrine://manifesto/ci",
        "doctrine://docs/CI-MANIFESTO%234.1",
        "doctrine://shared/security",
        "doctrine://profile/engineer/preamble",
        "doctrine://rule/one",
        "doctrine://skill/build",
        "doctrine://python",
    ],
)
def test_every_printed_document_kind_reads_as_through_the_tool(
    home: Path, capsys: pytest.CaptureFixture[str], address: str
) -> None:
    mounted = LIBRARY.home(home)
    addresses = {row.uri for row in serving.entries(mounted)}
    addresses.update("doctrine://docs/" + quote(row["id"], safe="/") for row in store.record(home)["docs"])
    assert address in addresses or address in store.index(home)
    expected = serving.render(mounted, address, depth=0)[0]
    assert cli.main(["read", address, "--home", str(home)]) == 0, address
    assert capsys.readouterr().out == expected, address


@pytest.mark.feature("doctrine-command-addresses")
@pytest.mark.parametrize("name", ["doctrine://ci/4.1", "doctrine://docs/CI-MANIFESTO%234.1"])
def test_addresses_follow_explicit_depth(home: Path, capsys: pytest.CaptureFixture[str], name: str) -> None:
    assert cli.main(["read", name, "--depth", "1", "--home", str(home)]) == 0
    assert capsys.readouterr().out == serving.render(LIBRARY.home(home), name, depth=1)[0]


@pytest.mark.feature("doctrine-command-addresses")
def test_unknown_address_names_the_nearest_document(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["read", "doctrine://shared/securit", "--home", str(home)]) == 1
    assert "shared/security" in capsys.readouterr().err


@pytest.mark.feature("doctrine-command-addresses")
def test_registered_address_check_runs_without_test_packages() -> None:
    import subprocess
    import sys

    script = (
        "import sys; from scripts.feature_checks.register import Register; "
        "assert 'pytest' not in sys.modules; assert Register()['doctrine-command-addresses']()"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("doctrine-command-addresses")
def test_address_check_refuses_a_command_that_rejects_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.doctrine import address_check

    monkeypatch.setattr(cli, "main", lambda _arguments: 1)
    assert not address_check.holds()


@pytest.mark.feature("doctrine-command-addresses")
def test_a_printed_child_inside_a_stored_section_reads_the_child(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_home(tmp_path / "nested", {"CI-MANIFESTO#4.1": "## 4.1 Delivery\nROOT\n### 4.1.1 Child\nCHILD\n"})
    address = next(row.uri for row in serving.entries(LIBRARY.home(root)) if row.section == "4.1.1")
    assert cli.main(["read", address, "--home", str(root)]) == 0
    assert capsys.readouterr().out == serving.render(LIBRARY.home(root), address, depth=0)[0]


@pytest.mark.feature("doctrine-command-addresses")
def test_default_read_preserves_a_stored_section_with_children(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = "## 4.1 Delivery\nROOT\n### 4.1.1 Child\nCHILD\n"
    root = write_home(tmp_path / "nested", {"CI-MANIFESTO#4.1": text})
    assert cli.main(["read", "CI-MANIFESTO#4.1", "--home", str(root)]) == 0
    assert capsys.readouterr().out == text


@pytest.mark.feature("doctrine-command-addresses")
def test_depth_finds_the_heading_of_a_section_stored_without_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    child = "### 4.1 Child\nCHILD\n"
    root = write_home(tmp_path / "bare", {"CI-MANIFESTO#4": f"## 4 Delivery\n{child}", "CI-MANIFESTO#4.1": "BARE\n"})
    assert cli.main(["read", "CI-MANIFESTO#4.1", "--depth", "1", "--home", str(root)]) == 0
    assert capsys.readouterr().out == f"{child}BARE\n"
