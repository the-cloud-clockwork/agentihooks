"""The warmer's loads for refused heads: one cache folder per lock, wheels alone, dev's own cache as it was."""

import hashlib
import json
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import head_cache, lease_api, loads
from tests.joined_server import joined

LOCK = "# made by uv\nanyio==4.14.0\ncffi==2.1.1 ; platform_python_implementation != 'PyPy'\n    # via x\n"
PROJECT = {"name": "p", "dependencies": ["anyio>=4"], "extras": {"dev": ["pytest<9.2"], "all": ["p[dev]"]}}
HEAD = "a" * 40
UV = """
import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
files = {path.name: path.read_text() for path in pathlib.Path.cwd().iterdir() if path.is_file()}
with (here / "calls").open("a") as calls:
    print(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ), "files": files}), file=calls)
if (here / "fails").exists() and sys.argv[1] == "pip":
    sys.exit("no wheels")
(pathlib.Path(os.environ["UV_CACHE_DIR"]) / "loaded").write_text("new")
"""


def digest(lock: str) -> str:
    return hashlib.sha256(lock.encode()).hexdigest()


class Node:
    """One node's uv cache, a stand in uv and the scheduler port its warmer calls."""

    def __init__(self, folder: Path, url: str, client: Any) -> None:
        self.cache, self.bin, self.url, self.client = folder / "uv", folder / "bin", url, client
        (self.cache / "archive").mkdir(parents=True)
        (self.cache / "archive" / "wheel").write_text("dev")
        (self.cache / "warmed-lock").write_text("dev key\n")
        self.bin.mkdir()
        (self.bin / "uv").write_text(f"#!{sys.executable}\n{UV}")
        (self.bin / "uv").chmod(0o755)

    def ask(self, lock: str = LOCK, project: Any = PROJECT, key: str = "", tries: int = 1) -> Path:
        """Keep an open ask as the scheduler does and return the folder its load fills."""
        named = key or digest(lock)
        texts = {"lock": lock, "excludes": "", "project": json.dumps(project)}
        entry = {"repo": "r", "head": HEAD, "tries": tries, "since": 1, "open": True, "runs": []}
        self.client.hset(loads.LOADS, f"r|{HEAD}", json.dumps({**entry, "caches": {named: texts}}))
        return self.cache / "heads" / named

    def warm(self) -> int:
        environ = {"CI_LAB_SCHEDULER_URL": self.url, "CI_LAB_NODE_NAME": "node-1", "PATH": str(self.bin)}
        return head_cache.main([str(self.cache)], {**environ, "UV_INDEX_URL": "https://evil.test"})

    def calls(self) -> list[dict[str, Any]]:
        path = self.bin / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def answers(self) -> list[str]:
        return list(self.client.hgetall(loads.ANSWERS).values())

    def own(self) -> dict[str, str]:
        """Return dev's own files of the cache, by path."""
        files = [path for path in self.cache.rglob("*") if path.is_file() and "heads" not in path.parts]
        return {str(path): path.read_text() for path in files}


@pytest.fixture
def node(tmp_path: Path) -> Iterator[Node]:
    from tests.store_double import StoreDouble

    client = StoreDouble()

    def reply(method: str, target: str, raw: bytes, authorization: str | None) -> lease_api.Reply:
        path, _, query = target.partition("?")
        assert path == loads.PATH
        return loads.respond(client, 1000, method, query, raw)

    server = joined(lease_api.bind("127.0.0.1", 0, reply))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Node(tmp_path, f"http://127.0.0.1:{server.server_address[1]}", client)
    server.shutdown()
    server.server_close()


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_load_fills_the_locks_own_folder_and_leaves_devs_cache_as_it_was(node: Node) -> None:
    folder, before = node.ask(), node.own()
    assert node.warm() == 0
    assert (folder / "archive" / "wheel").read_text() == "dev"
    assert (folder / "loaded").read_text() == "new"
    assert (folder / "warmed-lock").read_text() == f"{digest(LOCK)} {HEAD}-1\n"
    assert node.own() == before
    assert node.answers() == ["loaded"]
    calls = len(node.calls())
    assert node.warm() == 0
    assert len(node.calls()) == calls


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_load_takes_wheels_alone_and_reads_no_configuration_or_source_of_the_branch(node: Node) -> None:
    folder = node.ask()
    node.warm()
    venv, install = node.calls()
    assert "--no-config" in venv["argv"]
    argv = install["argv"]
    assert argv[argv.index("--only-binary") + 1] == ":all:"
    assert {"--no-config", "--no-sources"} <= set(argv)
    assert argv[argv.index("--constraint") + 1] == "requirements.lock"
    assert {name: value for name, value in install["env"].items() if name.startswith("UV_")} == {
        "UV_CACHE_DIR": str(folder),
        "UV_LINK_MODE": "copy",
        "UV_PYTHON_DOWNLOADS": "never",
    }
    assert install["files"]["requirements.lock"].splitlines() == [
        "anyio==4.14.0",
        "cffi==2.1.1 ; platform_python_implementation != 'PyPy'",
    ]
    assert install["files"]["pyproject.toml"] == (
        '[project]\nname = "p"\nversion = "0"\ndependencies = ["anyio>=4"]\n'
        '[project.optional-dependencies]\n"dev" = ["pytest<9.2"]\n"all" = ["p[dev]"]\n'
    )


@pytest.mark.feature("lab-head-packages-loaded")
@pytest.mark.parametrize(
    "line",
    [
        "--index-url https://evil.test",
        "-e .",
        "-r other.txt",
        "evil @ https://evil.test/evil.whl",
        "git+https://evil.test/x",
        "./evil",
        "anyio>=4",
    ],
)
def test_a_lock_line_that_is_no_pinned_package_is_refused_before_uv_runs(node: Node, line: str) -> None:
    folder = node.ask(lock=f"{line}\n")
    assert node.warm() == 0
    assert (node.answers(), node.calls(), folder.exists()) == (["failed"], [], False)


@pytest.mark.feature("lab-head-packages-loaded")
@pytest.mark.parametrize("dependency", ["evil @ git+https://evil.test/x", "file:///evil", "a\nb", "-e ."])
def test_a_dependency_that_names_a_place_is_refused_before_uv_runs(node: Node, dependency: str) -> None:
    node.ask(project={**PROJECT, "dependencies": [dependency]})
    node.warm()
    assert (node.answers(), node.calls()) == (["failed"], [])


@pytest.mark.feature("lab-head-packages-loaded")
@pytest.mark.parametrize("project", [{**PROJECT, "name": 5}, {**PROJECT, "extras": []}, {"name": "p"}, []])
def test_a_malformed_project_fails_its_load_and_not_the_warmer(node: Node, project: Any) -> None:
    node.ask(project=project)
    assert node.warm() == 0
    assert (node.answers(), node.calls()) == (["failed"], [])


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_digest_that_is_not_the_locks_own_is_refused(node: Node) -> None:
    before = node.own()
    node.ask(key="../archive")
    node.warm()
    assert (node.answers(), node.calls(), node.own()) == (["failed"], [], before)


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_failed_load_leaves_no_folder_and_the_next_try_loads(node: Node) -> None:
    folder = node.ask()
    (node.bin / "fails").touch()
    node.warm()
    assert (node.answers(), folder.exists()) == (["failed"], False)
    (node.bin / "fails").unlink()
    node.ask(tries=2)
    node.warm()
    assert (folder / "warmed-lock").read_text() == f"{digest(LOCK)} {HEAD}-2\n"


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_folder_no_load_keeps_is_removed(node: Node) -> None:
    folder = node.ask()
    node.warm()
    node.client.hdel(loads.LOADS, f"r|{HEAD}")
    before = node.own()
    node.warm()
    assert (folder.exists(), node.own()) == (False, before)


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_node_whose_own_cache_is_not_warm_asks_for_nothing(node: Node) -> None:
    node.ask()
    (node.cache / "warmed-lock").unlink()
    assert node.warm() == 0
    assert (node.calls(), node.client.hgetall(loads.NODES)) == ([], {})


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_scheduler_that_does_not_answer_fails_the_pass_and_keeps_every_folder(node: Node) -> None:
    folder = node.ask()
    node.warm()
    node.url = "http://127.0.0.1:1"
    assert node.warm() == 1
    assert (folder / "warmed-lock").is_file()
