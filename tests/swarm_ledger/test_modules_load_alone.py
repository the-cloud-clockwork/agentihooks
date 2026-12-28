"""Every ledger module loads alone, in a Python where no other module set the search path first."""

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "scripts" / "swarm_ledger"
MODULES = sorted(
    ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__") for path in LEDGER.rglob("*.py")
)
NEIGHBOURS = {path.stem for path in LEDGER.glob("*.py")} - {"__init__"}
NAMES = "|".join(sorted(NEIGHBOURS))
BARE_IMPORT = re.compile(
    rf"\bfrom[\s\\]+(?:{NAMES})\b|(?:^|[:;])[\s\\]*import\b(?:\\\n|[^\n])*?\b(?:{NAMES})\b", re.MULTILINE
)
LOADED_TOGETHER = """
import collections, importlib, sys
from pathlib import Path
from scripts import swarm_ledger

sys.path.insert(0, str(swarm_ledger.HERE))
for name, _ in swarm_ledger.TOOLS.values():
    importlib.import_module(name)
for name in ("ledger", "api_service", "ledger_hook", "repository"):
    importlib.import_module(f"scripts.swarm_ledger.{name}")
files = [getattr(module, "__file__", None) or "" for module in list(sys.modules.values())]
copies = collections.Counter(file for file in files if Path(file).is_relative_to(swarm_ledger.HERE))
assert copies[str(swarm_ledger.HERE / "ledger_core.py")] == 1, copies
print(sorted(Path(file).name for file, count in copies.items() if count > 1))
"""
PRODUCT = sorted(path for folder in ("scripts", "hooks", "tests") for path in (ROOT / folder).rglob("*.py"))


def search_path() -> str:
    return os.pathsep.join([str(ROOT), *(entry for entry in sys.path if entry and Path(entry).resolve() != LEDGER)])


def bare_imports(source: str) -> list[str]:
    """The ledger modules a source names without their package, parsing only a source whose text shows such an import."""
    if not BARE_IMPORT.search(source):
        return []
    named: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            named += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            named.append(node.module or "")
    return sorted(NEIGHBOURS.intersection(named))


def fresh_python(code: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": search_path()},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout.strip()


@pytest.mark.feature("ledger-modules-load-alone")
@pytest.mark.parametrize("module", MODULES)
def test_a_ledger_module_loads_alone_in_a_fresh_python(module: str) -> None:
    fresh_python(f"import importlib; importlib.import_module({module!r})")


@pytest.mark.feature("ledger-modules-load-alone")
def test_the_server_the_command_and_the_hook_together_hold_one_copy_of_each_ledger_module() -> None:
    assert fresh_python(LOADED_TOGETHER) == "[]"


@pytest.mark.feature("ledger-modules-load-alone")
def test_no_module_names_a_ledger_module_without_its_package() -> None:
    """A bare name loads the file a second time, with a lock and a ledger folder of its own."""
    found = {str(path.relative_to(ROOT)): bare_imports(path.read_text(encoding="utf-8")) for path in PRODUCT}
    assert {path: names for path, names in found.items() if names} == {}


@pytest.mark.feature("ledger-modules-load-alone")
def test_a_bare_import_is_found_at_the_top_and_inside_a_function() -> None:
    source = "import ledger_core as core\ndef f():\n    from ledger_gate import plural\n"
    assert bare_imports(source) == ["ledger_core", "ledger_gate"]
    assert bare_imports("from scripts.swarm_ledger import ledger_core\nfrom . import ledger_gate\n") == []


@pytest.mark.feature("ledger-modules-load-alone")
def test_every_form_of_a_bare_import_is_found_and_a_source_without_one_is_not_parsed() -> None:
    forms = (
        "import os, ledger_core\n",
        "import os, \\\n    ledger_core\n",
        "from \\\n    ledger_core import HERE\n",
        "from ledger_core import (\n    HERE,\n)\n",
        "import os; import ledger_core as core\n",
        "if True: import ledger_core\n",
        "if True:\\\n    import ledger_core\n",
        "try:\n\timport ledger_core\nexcept ImportError: from ledger_core import HERE\n",
    )
    assert {form: bare_imports(form)[:1] for form in forms} == {form: ["ledger_core"] for form in forms}
    unparsable = "from scripts.swarm_ledger import ledger_core\nimport scripts.swarm_ledger.ledger_gate\n("
    assert bare_imports(unparsable) == []
