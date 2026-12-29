import json
import re
import shutil
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "profiles" / "package"
LEAKS = re.compile(
    r"\b(anton|smith|tcc|homeofanton|litellm|openbao|plane|manifesto|nestor|colt|nestorcolt|agenticore-app)\b"
    r"|gateway[ _-]tools|§|cloudclockwork"
    r"|\bclockwork\b(?!(?<=github\.com/the-cloud-clockwork)/agentihooks\b(?!-)"
    r"|(?<=//the-cloud-clockwork)\.github\.io/agentihooks\b(?!-))"
    r"|\b10\.\d+\.\d+\.\d+|\b192\.168\.\d+\.\d+|\b172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|[\w.+-]+@gmail\.com",
    re.IGNORECASE,
)


CITATIONS = re.compile(r"\bmanifesto\b|§", re.IGNORECASE)


def _decoded_leak(value: object, cited: bool) -> str | None:
    """The first string under a decoded JSON value that names something internal, else None."""
    if isinstance(value, str):
        return value if LEAKS.search(CITATIONS.sub(" ", value) if cited else value) else None
    if isinstance(value, dict):
        for key, sub in value.items():
            if (leak := _decoded_leak(key, cited)) is not None or (leak := _decoded_leak(sub, cited)) is not None:
                return leak
        return None
    if isinstance(value, list):
        for item in value:
            if (leak := _decoded_leak(item, cited)) is not None:
                return leak
        return None
    return None


def internal_names(root: Path) -> dict[str, list[str]]:
    """Every line naming something internal, plus a JSON file's own decoded strings, so an escaped spelling never
    passes; the package manifestos may name manifestos and cite their sections."""
    found = {}
    for path in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        cited = path.relative_to(root).parts[0] == "manifestos" or path.name == "doctrine.yaml"
        text = path.read_text(errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            if LEAKS.search(CITATIONS.sub(" ", line) if cited else line):
                found.setdefault(str(path.relative_to(root)), []).append(f"{number}: {line.strip()}")
        if path.suffix == ".json":
            try:
                decoded = json.loads(text)
            except ValueError:
                decoded = None
            leak = _decoded_leak(decoded, cited)
            if leak is not None:
                found.setdefault(str(path.relative_to(root)), []).append(f"json: {leak}")
    return found


def test_package_names_nothing_internal():
    assert internal_names(PACKAGE) == {}


@pytest.mark.parametrize(
    "planted",
    [
        "the anton cluster",
        "Smith",
        "the tcc servers",
        "homeofanton",
        "LiteLLM",
        "openbao",
        "plane",
        "gateway tools",
        "gateway_tools",
        "host 10.0.0.12",
        "host 192.168.1.4",
        "host 172.20.3.9",
        "see the manifesto",
        "§4",
        "Nestor",
        "colt",
        "someone@gmail.com",
        "the-cloud-clockwork",
        "The-Cloud-Clockwork/antoncore",
        "https://github.com/the-cloud-clockwork/agentihooks-bundle/pull/1",
        "the actor nestorcolt",
        "agenticore-app[bot]",
        "tcc-main-ci[bot]",
        "runs-on: anton-oss-light",
        "the anton-oss-queue pool",
        "langfuse.homeofanton.com",
        "TheCloudClockwork",
        "repos/the-cloud-clockwork/agentihooks",
        "the-cloud-clockwork.github.io agentihooks",
        "clockwork/agentihooks",
    ],
)
def test_package_scan_turns_red_on_a_planted_name(tmp_path, planted):
    tree = tmp_path / "package"
    shutil.copytree(PACKAGE, tree, ignore=shutil.ignore_patterns("__pycache__"))
    (tree / "skills" / "planted.md").write_text(f"# Notes\n\nWritten for {planted}.\n")

    assert internal_names(tree)["skills/planted.md"] == [f"3: Written for {planted}."]


def test_package_scan_turns_red_on_a_planted_escaped_name_in_json(tmp_path):
    tree = tmp_path / "package"
    shutil.copytree(PACKAGE, tree, ignore=shutil.ignore_patterns("__pycache__"))
    (tree / "skills" / "planted.json").write_text('{"note": "g\\u0061teway-tools"}')

    assert internal_names(tree)["skills/planted.json"] == ["json: gateway-tools"]


def test_a_package_manifesto_may_cite_sections_but_names_nothing_internal(tmp_path: Path) -> None:
    tree = tmp_path / "package"
    shutil.copytree(PACKAGE, tree, ignore=shutil.ignore_patterns("__pycache__"))
    (tree / "manifestos" / "planted.md").write_text("# Notes\n\nSee the CI Manifesto §2.1.\n\nWritten for anton.\n")
    (tree / "skills" / "cited.md").write_text("# Notes\n\nSee the CI Manifesto.\n")

    found = internal_names(tree)

    assert found["manifestos/planted.md"] == ["5: Written for anton."]
    assert found["skills/cited.md"] == ["3: See the CI Manifesto."]


@pytest.mark.feature("package-fastmcp-doctrine")
def test_package_doctrine_may_name_public_documents_but_refuses_private_names(tmp_path: Path) -> None:
    sidecar = tmp_path / "doctrine.yaml"
    sidecar.write_text(
        "documents:\n  fastmcp:\n    path: manifestos/FASTMCP-MANIFESTO.md\n    title: FastMCP Manifesto\n"
    )
    assert internal_names(tmp_path) == {}

    sidecar.write_text(sidecar.read_text() + "note: the anton cluster\n")
    assert internal_names(tmp_path) == {"doctrine.yaml": ["5: note: the anton cluster"]}


@pytest.mark.feature("package-fastmcp-doctrine")
@pytest.mark.parametrize("relative", ["skills/nested/doctrine.yaml", "rules/doctrine.yaml"])
def test_nested_doctrine_files_cannot_use_the_package_root_citation_exception(
    tmp_path: Path, relative: str
) -> None:
    sidecar = tmp_path / relative
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text("read: FastMCP Manifesto §1\n")
    assert relative in internal_names(tmp_path)


@pytest.mark.parametrize(
    "clean",
    [
        "planet",
        "airplane",
        "host 172.15.0.1",
        "10.5 seconds",
        "colts",
        "clockworks",
        "https://github.com/the-cloud-clockwork/agentihooks/pull/913",
        "https://the-cloud-clockwork.github.io/agentihooks/docs/",
    ],
)
def test_package_scan_passes_words_that_only_contain_a_name(clean):
    assert not LEAKS.search(clean)
