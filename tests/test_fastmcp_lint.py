from pathlib import Path

import pytest
import yaml

from scripts import fastmcp_lint
from scripts.ci_prepush import _lint_steps

pytestmark = pytest.mark.feature("mcp-server-lint")
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("attribute", sorted(fastmcp_lint.PRIVATE))
@pytest.mark.feature("mcp-server-lint")
def test_private_attributes_are_rejected(attribute: str) -> None:
    assert fastmcp_lint.source_faults("plant.py", f"mcp.{attribute}")


@pytest.mark.parametrize("root", fastmcp_lint.SOURCES)
@pytest.mark.feature("mcp-server-lint")
def test_every_source_root_is_scanned(tmp_path: Path, root: str) -> None:
    target = tmp_path / root
    if target.suffix != ".py":
        target /= "nested/plant.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("mcp._local_provider\n")
    assert any("_local_provider" in fault for fault in fastmcp_lint.faults(tmp_path))


@pytest.mark.parametrize("directory", ["services/mcp", "nested/adapter"])
@pytest.mark.feature("mcp-server-lint")
def test_a_service_directory_reports_a_private_manager_through_the_cli(
    tmp_path: Path, directory: str, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / directory
    source = root / "app/server.py"
    source.parent.mkdir(parents=True)
    source.write_text("mcp._tool_manager\n", encoding="utf-8")
    assert fastmcp_lint.main(["--root", str(root)]) == 1
    output = capsys.readouterr().out
    assert "app/server.py" in output
    assert "_tool_manager" in output


@pytest.mark.feature("mcp-server-lint")
def test_a_service_directory_checks_its_instructions(tmp_path: Path) -> None:
    root = tmp_path / "services/mcp"
    source = root / "app/_instructions.md"
    source.parent.mkdir(parents=True)
    source.write_text("x" * 2001, encoding="utf-8")
    assert any("app/_instructions.md" in fault for fault in fastmcp_lint.faults(root))


@pytest.mark.parametrize("directory", ["tests", "image_tests"])
@pytest.mark.feature("mcp-server-lint")
def test_a_service_directory_ignores_test_trees(tmp_path: Path, directory: str) -> None:
    root = tmp_path / "services/mcp"
    source = root / "app/server.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        'from fastmcp import FastMCP\nmcp = FastMCP("probe", on_duplicate="error", mask_error_details=True)\n',
        encoding="utf-8",
    )
    fixture = root / directory / "nested/plant.py"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("mcp._tool_manager\n", encoding="utf-8")
    (fixture.parent / "_instructions.md").write_text("x" * 2001, encoding="utf-8")
    assert fastmcp_lint.faults(root) == []


@pytest.mark.feature("mcp-server-lint")
def test_a_repository_root_keeps_its_source_allowlist(tmp_path: Path) -> None:
    source = tmp_path / "hooks/mcp/server.py"
    source.parent.mkdir(parents=True)
    source.write_text("value = 1\n", encoding="utf-8")
    outside = tmp_path / "services/mcp/app/server.py"
    outside.parent.mkdir(parents=True)
    outside.write_text("mcp._tool_manager\n", encoding="utf-8")
    assert fastmcp_lint.faults(tmp_path) == []


@pytest.mark.parametrize(
    "source",
    [
        "@mcp.tool()\ndef action(): pass",
        "@mcp.tool\ndef action(): pass",
        "def action(): pass\nmcp.tool(action)",
        "def action(): pass\nmcp.tool()(action)",
        "def action(): pass\nTOOLS = (action,)",
        "def action(): pass\nTOOLS: tuple = (action,)",
    ],
)
@pytest.mark.feature("mcp-server-lint")
def test_sync_registrations_are_rejected(source: str) -> None:
    assert any("async def" in fault for fault in fastmcp_lint.source_faults("plant.py", source))


@pytest.mark.parametrize(
    "source",
    [
        "@mcp.tool()\nasync def action(): pass",
        "async def action(): pass\nmcp.tool()(action)",
        "async def action(): pass\nTOOLS = (action,)",
    ],
)
@pytest.mark.feature("mcp-server-lint")
def test_async_registrations_pass(source: str) -> None:
    assert fastmcp_lint.source_faults("plant.py", source) == []


@pytest.mark.parametrize("name", ["a_list", "a_show", "a_status", "a_lookup", "a_read", "list_a", "read_a"])
@pytest.mark.feature("mcp-server-lint")
def test_reader_names_require_a_hint(name: str) -> None:
    source = f"@mcp.tool()\nasync def {name}(): pass"
    assert any("readOnlyHint" in fault for fault in fastmcp_lint.source_faults("plant.py", source))
    unrelated = f"async def {name}(): pass\nTOOLS = ({name},)\ntool(mcp, reads=True)(other)"
    assert any("readOnlyHint" in fault for fault in fastmcp_lint.source_faults("plant.py", unrelated))
    source = f"@mcp.tool(annotations={{'readOnlyHint': True}})\nasync def {name}(): pass"
    assert fastmcp_lint.source_faults("plant.py", source) == []


@pytest.mark.feature("mcp-server-lint")
def test_reader_annotations_resolve_named_constants() -> None:
    for field in ("readOnlyHint", "read_only_hint"):
        source = f"from mcp.types import ToolAnnotations\nREADS = ToolAnnotations({field}=True)\n"
        source += "@mcp.tool(annotations=READS)\nasync def items_list(): pass"
        assert fastmcp_lint.source_faults("plant.py", source) == []
        table = f"READS = ToolAnnotations({field}=True)\nasync def items_list(): pass\nTOOLS = (items_list,)\n"
        table += "for function in TOOLS:\n    mcp.tool(function, annotations=READS)"
        assert fastmcp_lint.source_faults("plant.py", table) == []
        for readers in ("(items_list,)", "frozenset({items_list})"):
            table = f"async def items_list(): pass\nTOOLS = (items_list,)\nREADERS = {readers}\n"
            table += f"for function in TOOLS:\n    mcp.tool(function, annotations=ToolAnnotations({field}=function in READERS))"
            assert fastmcp_lint.source_faults("plant.py", table) == []
            assert fastmcp_lint.source_faults("plant.py", table.replace(f"READERS = {readers}", "READERS = ()"))
            assert fastmcp_lint.source_faults("plant.py", table.replace("function in READERS", "other in READERS"))
            aliased = table.replace(
                "    mcp.tool(function,",
                "    registered = wrap(function) if function is writer else function\n    mcp.tool(registered,",
            )
            assert fastmcp_lint.source_faults("plant.py", aliased) == []


@pytest.mark.feature("mcp-server-lint")
def test_middle_reader_words_do_not_require_a_hint() -> None:
    assert fastmcp_lint.source_faults("plant.py", "@mcp.tool()\nasync def a_list_b(): pass") == []


@pytest.mark.parametrize("length,dirty", [(1024, False), (1025, True)])
@pytest.mark.feature("mcp-server-lint")
def test_docstring_boundary(length: int, dirty: bool) -> None:
    source = f'@mcp.tool()\nasync def action():\n    """{"x" * length}\n\nRest."""'
    assert bool(fastmcp_lint.source_faults("plant.py", source)) is dirty
    override = source.replace("@mcp.tool()", "@mcp.tool(description='short')")
    assert bool(fastmcp_lint.source_faults("plant.py", override)) is dirty


@pytest.mark.parametrize(
    "options", ["", "on_duplicate='error'", "mask_error_details=True", "on_duplicate='warn', mask_error_details=True"]
)
@pytest.mark.feature("mcp-server-lint")
def test_composition_policy_is_explicit(options: str) -> None:
    assert fastmcp_lint.source_faults("plant.py", f"from fastmcp import FastMCP\nmcp = FastMCP('test', {options})")


@pytest.mark.feature("mcp-server-lint")
def test_composition_policy_passes() -> None:
    source = "from fastmcp import FastMCP\nmcp = FastMCP('test', on_duplicate='error', mask_error_details=True)"
    assert fastmcp_lint.source_faults("plant.py", source) == []


@pytest.mark.feature("mcp-server-lint")
def test_old_import_is_rejected() -> None:
    assert fastmcp_lint.source_faults("plant.py", "from mcp.server.fastmcp import FastMCP")


@pytest.mark.parametrize("text", ["x" * 2001 + ".", "x" * 512 + ".", "unfinished"])
@pytest.mark.feature("mcp-server-lint")
def test_instruction_plants_are_rejected(tmp_path: Path, text: str) -> None:
    target = tmp_path / "hooks/mcp/_instructions.md"
    target.parent.mkdir(parents=True)
    target.write_text(text)
    assert fastmcp_lint.faults(tmp_path)


@pytest.mark.feature("mcp-server-lint")
def test_instruction_boundaries_pass(tmp_path: Path) -> None:
    target = tmp_path / "hooks/mcp/_instructions.md"
    target.parent.mkdir(parents=True)
    target.write_text("x" * 511 + "." + "\n\n" + "x" * 1486)
    assert fastmcp_lint.faults(tmp_path) == []


@pytest.mark.feature("mcp-server-lint")
def test_current_tree_is_clean() -> None:
    assert fastmcp_lint.faults(ROOT) == []


@pytest.mark.feature("mcp-server-lint")
def test_prepush_runs_ast_gate() -> None:
    commands = [command for _, command in _lint_steps(ROOT)]
    assert any(command[1:3] == ["-m", "scripts.fastmcp_lint"] for command in commands)


@pytest.mark.feature("mcp-server-lint")
def test_ci_lint_runs_ast_gate_beside_size_limits() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["lint"]["steps"]
    size = next(index for index, step in enumerate(steps) if "scripts.size_limits" in step.get("run", ""))
    assert "scripts.fastmcp_lint" in steps[size + 1]["run"]
