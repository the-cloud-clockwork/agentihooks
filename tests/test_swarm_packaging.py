import ast
import fnmatch
import importlib.metadata
import json
import os
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def test_ledger_dependencies_exclude_workstation_tools():
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    requirements = project["optional-dependencies"]["ledger"]
    names = {requirement.split(">=")[0] for requirement in requirements}
    assert {"jsonschema", "requests"} <= names
    assert not names & {"mcp", "playwright", "tree-sitter", "opentelemetry-sdk"}
    assert len(requirements) < len(project["dependencies"])


def test_swarm_image_installs_every_ledger_dependency_from_its_hashed_lock():
    root = Path(__file__).parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    wanted = {requirement.split(">=")[0].lower() for requirement in project["optional-dependencies"]["ledger"]}
    lock = (root / "docker/swarm/requirements.lock").read_text()
    pinned = {line.split("==")[0].lower() for line in lock.splitlines() if "==" in line and not line.startswith(" ")}
    assert wanted <= pinned
    assert "requests" in pinned
    assert all("--hash=sha256:" in block for block in lock.split("==")[1:])
    dockerfile = (root / "Dockerfile").read_text()
    assert "--require-hashes -r requirements.lock" in dockerfile
    assert "!docker/swarm/requirements.lock" in (root / ".dockerignore").read_text().splitlines()


def _swarm_image_pins() -> set[str]:
    """Return the canonical name of every distribution the swarm image lock pins."""
    lock = (Path(__file__).parents[1] / "docker/swarm/requirements.lock").read_text()
    return {canonicalize_name(line.split("==")[0]) for line in lock.splitlines() if "==" in line and line[0] != " "}


def test_the_swarm_image_lock_pins_none_of_the_packages_the_swarm_smoke_refuses() -> None:
    assert "playwright" not in _swarm_image_pins()
    assert {"tree-sitter", "tree-sitter-bash"} <= _swarm_image_pins()


@pytest.mark.feature("swarm-controller-pass-telemetry")
def test_the_swarm_image_lock_pins_the_metrics_exporter_and_everything_it_needs() -> None:
    needed: set[str] = set()
    pending = ["opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-http"]
    while pending:
        name = canonicalize_name(pending.pop())
        if name in needed:
            continue
        needed.add(name)
        requirements = [Requirement(text) for text in importlib.metadata.requires(name) or []]
        pending.extend(r.name for r in requirements if r.marker is None or r.marker.evaluate({"extra": ""}))
    assert {"protobuf", "opentelemetry-proto", "requests"} <= needed
    assert needed <= _swarm_image_pins()


@pytest.mark.feature("swarm-controller-pass-telemetry")
def test_the_swarm_smoke_asks_for_the_metrics_exporter_the_tick_uses() -> None:
    smoke = (Path(__file__).parents[1] / "scripts/packaging/swarm-smoke.sh").read_text()
    assert "import hooks.observability.otel_delta" in smoke
    assert '{"opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-http"} <= set(packages)' in smoke
    assert '"playwright" not in set(packages)' in smoke
    assert '{"tree-sitter", "tree-sitter-bash"} <= set(packages)' in smoke


def _module_file(root: Path, module: str) -> Path | None:
    """Return the source file of a repository module, or None when it is not one."""
    base = root.joinpath(*module.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _image_third_party_imports(root: Path, entry_points: list[str]) -> set[str]:
    """Return the third party top level modules imported at module level from the entry points onward."""
    seen: set[str] = set()
    pending = list(entry_points)
    third_party: set[str] = set()
    while pending:
        module = pending.pop()
        source = _module_file(root, module)
        if module in seen or source is None:
            continue
        seen.add(module)
        pending.extend(".".join(module.split(".")[:depth]) for depth in range(1, module.count(".") + 1))
        package = module if source.name == "__init__.py" else module.rpartition(".")[0]
        for node in ast.parse(source.read_text()).body:
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                parts = package.split(".")[: len(package.split(".")) - node.level + 1] if node.level else []
                base = ".".join(parts + ([node.module] if node.module else []))
                names = [base] + [f"{base}.{alias.name}" for alias in node.names]
            for name in names:
                top = name.split(".")[0]
                if top in {"scripts", "hooks", "profiles"}:
                    pending.append(name)
                elif top not in sys.stdlib_module_names and top != "__future__":
                    third_party.add(top)
    return third_party


@pytest.mark.skipif("MUTANT_UNDER_TEST" in os.environ, reason="the mutated copy imports mutmut at module level")
def test_swarm_image_lock_pins_every_distribution_its_entry_points_import() -> None:
    root = Path(__file__).parents[1]
    lock = (root / "docker/swarm/requirements.lock").read_text()
    pinned = {line.split("==")[0].lower() for line in lock.splitlines() if "==" in line and not line.startswith(" ")}
    hub = sorted(f"scripts.hub.{source.stem}" for source in (root / "scripts/hub").glob("*.py"))
    lab = sorted(
        ".".join(source.relative_to(root).with_suffix("").parts).removesuffix(".__init__")
        for source in (root / "scripts/ci_lab").rglob("*.py")
    )
    third_party = _image_third_party_imports(
        root, ["scripts.entry", "scripts.install", "scripts.swarm_ledger", *hub, *lab]
    )
    distributions = importlib.metadata.packages_distributions()
    missing = sorted(
        module
        for module in third_party
        if not {name.lower().replace("_", "-") for name in distributions.get(module, [module])} & pinned
    )
    assert {"packaging", "yaml", "pytest", "mutmut", "libcst"} <= third_party
    assert missing == []


def test_the_nats_client_is_an_optional_extra_outside_a_plain_install():
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    extras = project["optional-dependencies"]
    assert extras["nats"] == ["nats-py>=2.9"]
    assert "nats-py>=2.9" in extras["all"]
    assert not [requirement for requirement in project["dependencies"] if requirement.startswith("nats")]


def test_the_swarm_image_lock_pins_the_nats_extra_with_hashes():
    root = Path(__file__).parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    wanted = {requirement.split(">=")[0].lower() for requirement in project["optional-dependencies"]["nats"]}
    lock = (root / "docker/swarm/requirements.lock").read_text().split("\n")
    pins = {line.split("==")[0].lower(): line for line in lock if "==" in line and not line.startswith(" ")}
    assert wanted == {"nats-py"}
    assert wanted <= pins.keys()
    hashes = lock[lock.index(pins["nats-py"]) + 1 :][:2]
    assert all(line.startswith("    --hash=sha256:") for line in hashes)


def test_the_swarm_image_installs_the_herdr_client_the_worker_lock_pins() -> None:
    root = Path(__file__).parents[1]
    dockerfile = (root / "Dockerfile").read_text()
    ignored = (root / ".dockerignore").read_text().splitlines()
    assert "!docker/swarm-node/versions.lock" in ignored
    assert "!docker/swarm-node/requirements.lock" in ignored
    assert "COPY docker/swarm-node/versions.lock docker/swarm-node/requirements.lock /opt/swarm-node/" in dockerfile
    assert 'worker_image.py install --tool herdr --architecture "$TARGETARCH"' in dockerfile
    assert "COPY --link=true --from=herdr /usr/local/bin/herdr /usr/local/bin/herdr" in dockerfile
    assert "herdrdev/herdr" not in dockerfile
    assert "sha256:" not in dockerfile.split("AS herdr")[1]
    bases = [line.split()[1] for line in dockerfile.splitlines() if line.startswith("FROM ")]
    assert len(bases) >= 3
    python = json.loads((root / "docker/swarm-node/versions.lock").read_text())["python"]
    assert set(bases) == {f"mirror.gcr.io/library/python:{python}-slim-bookworm"}
    assert "worker_image.py shell-packages --package openssh-client --package git)" in dockerfile
    assert '["debian_snapshot"]' in dockerfile
    keyed = json.loads((root / ".github/input-keys.json").read_text())["helm-kind"]["paths"]
    assert "docker/swarm-node" in keyed


@pytest.mark.feature("lab-scheduler-service")
def test_the_swarm_image_carries_the_locked_git_the_lab_mirror_expander_runs():
    root = Path(__file__).parents[1]
    dockerfile = (root / "Dockerfile").read_text()
    final = dockerfile.split("AS gh")[1]
    assert "worker_image.py shell-packages --package openssh-client --package git)" in final
    lock = json.loads((root / "docker/swarm-node/versions.lock").read_text())
    assert lock["shell_packages"]["git"]
    smoke = (root / "scripts/packaging/swarm-image-clients.sh").read_text()
    assert "locked shell_packages git" in smoke
    assert "dpkg-query \"$image\" -W -f '${Version}' git" in smoke
    assert '--entrypoint git "$image" --version' in smoke


@pytest.mark.feature("image-gh-reads-job-logs")
def test_the_swarm_image_carries_gh_behind_the_app_token_wrapper_for_hub_pull_polls() -> None:
    root = Path(__file__).parents[1]
    dockerfile = (root / "Dockerfile").read_text()
    assert "COPY --link=true --from=gh /usr/bin/gh /usr/bin/gh" in dockerfile
    assert "COPY --link=true --chmod=0755 deploy/worker/gh /usr/local/bin/gh" in dockerfile
    assert "!deploy/worker/gh" in (root / ".dockerignore").read_text().splitlines()
    wrapper = (root / "deploy/worker/gh").read_text()
    assert "scripts.github_app_cli exec /usr/bin/gh" in wrapper


ABSENT_FROM_THE_IMAGE = {
    "docker/swarm-node/layout.json": "only the worker image starts agents, and it ships /opt/swarm-node/layout.json",
    "feature-map.json": "its reader checks no feature without the file",
    "pyproject.toml": "only a workstation install reads it",
}


def _imported(tree: ast.Module, module: str, package: str) -> set[str]:
    """Return every hooks and scripts module a module names in any import, its own parents included."""
    names = {".".join(module.split(".")[:depth]) for depth in range(1, module.count(".") + 1)}
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        inner = ast.iter_child_nodes(node)
        pending += [child for child in inner if isinstance(child, ast.stmt | ast.excepthandler | ast.match_case)]
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            parts = package.split(".")[: len(package.split(".")) - node.level + 1] if node.level else []
            base = ".".join(parts + ([node.module] if node.module else []))
            names |= {base, *(f"{base}.{alias.name}" for alias in node.names)}
    return {name for name in names if name.split(".")[0] in {"hooks", "scripts"}}


def _constant_path(node: ast.expr, source: Path, names: dict[str, Path | str]) -> Path | str | None:
    """Return the path or text an expression builds from __file__ and constants, None for any other expression."""
    match node:
        case ast.Constant(value=str(text)):
            return text
        case ast.Name(id="__file__"):
            return source
        case ast.Name(id=name):
            return names.get(name)
        case ast.Call(func=ast.Name(id="Path"), args=[inner]):
            return _constant_path(inner, source, names)
        case ast.Call(func=ast.Attribute(value=inner, attr="resolve")):
            return _constant_path(inner, source, names)
        case ast.Attribute(value=inner, attr="parent"):
            found = _constant_path(inner, source, names)
            return found.parent if isinstance(found, Path) else None
        case ast.Subscript(value=ast.Attribute(value=inner, attr="parents"), slice=ast.Constant(value=int(depth))):
            found = _constant_path(inner, source, names)
            return found.parents[depth] if isinstance(found, Path) else None
        case ast.BinOp(left=left, op=ast.Div(), right=right):
            start, end = _constant_path(left, source, names), _constant_path(right, source, names)
            return start / end if isinstance(start, Path) and end is not None else None
        case _:
            return None


def _unpackaged_files(root: Path, tree: ast.Module, source: Path) -> set[str]:
    """Return the repository files and folders outside the wheel's packages that a module names by a fixed path."""
    names: dict[str, Path | str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            found = _constant_path(node.value, source, names)
            if found is not None:
                names[node.targets[0].id] = found
    built = {_constant_path(node, source, names) for node in ast.walk(tree) if isinstance(node, ast.BinOp)}
    paths = {path for path in built if isinstance(path, Path) and path.is_relative_to(root) and path.exists()}
    whole = {path for path in paths if not any(path in other.parents for other in paths)}
    relative = {path.relative_to(root) for path in whole - {root}}
    return {
        path.as_posix()
        for path in relative
        if path.parts[0] not in {"hooks", "scripts", "profiles"} and not path.parts[0].startswith(".")
    }


def _image_files(root: Path, entry_points: list[str]) -> set[str]:
    """Return every unpackaged file the entry points and all they import, lazily too, name by a fixed path."""
    seen: set[str] = set()
    found: set[str] = set()
    pending = set(entry_points)
    while pending:
        module = pending.pop()
        source = _module_file(root, module)
        if module in seen or source is None:
            continue
        seen.add(module)
        text = source.read_text()
        tree = ast.parse(text)
        pending |= _imported(tree, module, module if source.name == "__init__.py" else module.rpartition(".")[0])
        if "__file__" in text:
            found |= _unpackaged_files(root, tree, source)
    return found


@pytest.mark.skipif("MUTANT_UNDER_TEST" in os.environ, reason="the mutated copy names other paths")
def test_the_swarm_image_copies_every_repository_file_its_modules_read() -> None:
    root = Path(__file__).resolve().parents[1]
    site = "/opt/venv/lib/python3.12/site-packages/"
    final = (root / "Dockerfile").read_text().rpartition("\nFROM ")[2]
    copies = [line.split()[-2:] for line in final.splitlines() if line.startswith("COPY ") and "--from=" not in line]
    copied = {source.rstrip("/") for source, target in copies if target == site + source}
    ignored = (root / ".dockerignore").read_text().splitlines()
    sent = [line[1:].rstrip("/") for line in ignored if line.startswith("!")]
    started = [
        f"scripts.{package}.{source.stem}"
        for package in ("hub", "swarm_ledger")
        for source in (root / "scripts" / package).glob("*.py")
    ]

    read = _image_files(root, ["scripts.swarm.controller", *started])

    assert {"media/agentihooks-logo.png", "docs/swarm-v2/schemas"} <= read
    assert {"observability/swarm-v2.json", "Swarm-v2.md"} <= read
    assert set(ABSENT_FROM_THE_IMAGE) <= read
    needed = read - set(ABSENT_FROM_THE_IMAGE)
    assert {path for path in needed if not {path, *map(str, Path(path).parents)} & copied} == set()
    assert {path for path in needed if not any(fnmatch.fnmatch(path, line) for line in sent)} == set()
