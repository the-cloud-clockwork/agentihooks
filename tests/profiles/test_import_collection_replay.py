import json
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUARDS = (
    "tests/profiles/test_read_only_shell.py",
    "tests/profiles/test_read_only_shell_tags.py",
    "tests/profiles/test_read_only_shell_process_substitution.py",
)
CHILD = r"""
import importlib.metadata
import importlib.util
import json
import sys

before = {
    "phase": "before",
    "python": sys.executable,
    "prefix": sys.prefix,
    "sys_path": sys.path,
    "loaded_profiles": {
        name: getattr(module, "__file__", None)
        for name, module in sys.modules.items()
        if name == "profiles" or name.startswith("profiles.")
    },
    "finders": [
        {
            "name": getattr(finder, "__name__", type(finder).__name__),
            "module": getattr(finder, "__module__", type(finder).__module__),
        }
        for finder in sys.meta_path
    ],
}
try:
    distribution = importlib.metadata.distribution("agentihooks")
    before["installed_version"] = distribution.version
    before["direct_url"] = distribution.read_text("direct_url.json")
except importlib.metadata.PackageNotFoundError:
    before["installed_version"] = None
print("PROFILE_REPLAY " + json.dumps(before), flush=True)

import pytest

code = pytest.main(["--collect-only", "-qq", "-n", "0", *sys.argv[1:]])
after = {
    "phase": "after",
    "code": int(code),
    "sys_path": sys.path,
    "loaded_profiles": {
        name: getattr(module, "__file__", None)
        for name, module in sys.modules.items()
        if name == "profiles" or name.startswith("profiles.")
    },
}
try:
    spec = importlib.util.find_spec("profiles.package")
    after["package_spec"] = None if spec is None else {
        "origin": spec.origin,
        "locations": list(spec.submodule_search_locations or ()),
    }
except (ImportError, ValueError) as error:
    after["package_error"] = f"{type(error).__name__}: {error}"
print("PROFILE_REPLAY " + json.dumps(after), flush=True)
raise SystemExit(code)
"""


@pytest.mark.parametrize("sibling", ("tests/auth/test_switch.py", "tests/test_bundle_pull.py"))
@pytest.mark.parametrize("guard_first", (False, True), ids=("sibling_first", "guard_first"))
def test_profile_import_collection_order(sibling: str, guard_first: bool) -> None:
    modules = (*GUARDS, sibling) if guard_first else (sibling, *GUARDS)
    result = subprocess.run(
        [sys.executable, "-c", CHILD, *modules],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    trace = {
        "modules": modules,
        "returncode": result.returncode,
        "snapshots": [
            json.loads(line.removeprefix("PROFILE_REPLAY "))
            for line in result.stdout.splitlines()
            if line.startswith("PROFILE_REPLAY ")
        ],
        "stdout_tail": result.stdout[-6000:] if result.returncode else "",
        "stderr_tail": result.stderr[-3000:],
    }
    warnings.warn("PROFILE_IMPORT_REPLAY " + json.dumps(trace), stacklevel=1)
    assert len(trace["snapshots"]) == 2, trace
    assert result.returncode == 0, trace
