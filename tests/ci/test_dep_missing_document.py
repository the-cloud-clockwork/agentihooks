"""A test that looked for a missing document runs again once that document is there."""

import json
from pathlib import Path

import pytest

from scripts import dep_manifest
from tests.ci.test_dep_loads import loads

SCRIPT = (
    "import subprocess, sys\nfrom pathlib import Path\nimport pytest\n"
    "def test_looks():\n    assert not Path('notes/guide.json').exists()\n"
    "def test_opens():\n    with pytest.raises(FileNotFoundError):\n        open('notes/guide.json')\n"
    "def test_looks_for_the_folder():\n    assert not Path('notes').is_dir()\n"
    "def test_child():\n"
    "    code = \"import os; os.path.exists('notes/guide.json')\"\n"
    "    subprocess.run([sys.executable, '-c', code], check=True)\n"
    "def test_other():\n    assert not Path('notes/other.json').exists()\n"
    "def test_none():\n    pass\n"
)


@pytest.mark.feature("missing-document-reruns-its-askers")
def test_a_planted_document_reruns_the_recorded_tests_that_looked_for_it_alone(tmp_path: Path) -> None:
    import subprocess

    root = tmp_path / "repository"
    loads(root, {"tests/test_sample.py": SCRIPT})
    subprocess.run(["git", "init", "-q", str(root)], check=True)

    def commit() -> str:
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=CI",
                "-c",
                "user.email=ci@example.invalid",
                "commit",
                "-qm",
                "document",
            ],
            check=True,
        )
        return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

    base = commit()
    part = dep_manifest.build(tmp_path / ".coverage", list((root / "inputs").glob("*.jsonl")), root, base, "e")
    packed = json.dumps(dep_manifest.pack(dep_manifest.merge([part], base, "e")))
    record = dep_manifest.unpack(json.loads(packed))

    def left_out(path: str) -> set[str]:
        planted = root / path
        planted.parent.mkdir(parents=True, exist_ok=True)
        planted.write_text("{}")
        head = commit()
        return {
            test.split("::")[1]
            for test in dep_manifest.plan(
                record, [(path, None, None)], "41", lambda: dep_manifest.relisted(record, root, head)
            )["tests"]
        }

    askers = {"test_looks", "test_opens", "test_child"}
    assert left_out("spare.json") == askers | {"test_other", "test_none"}
    assert left_out("notes/guide.json") == {"test_other", "test_none"}


@pytest.mark.feature("second-missing-file-reruns-its-asker")
@pytest.mark.parametrize("appeared", ["notes/first.json", "notes/second.json", "notes/third.json"])
def test_any_missing_file_a_started_process_looked_for_reruns_its_test_alone(tmp_path: Path, appeared: str) -> None:
    root = tmp_path / "repository"
    script = (
        "import subprocess, sys\n"
        "def start(code):\n    subprocess.run([sys.executable, '-c', 'import os; ' + code], check=True)\n"
        "def test_asks():\n"
        "    start(\"[os.path.exists(f'notes/{name}.json') for name in ('second', 'first')]\")\n"
        "    start(\"os.path.exists('notes/third.json')\")\n"
        "def test_other():\n    start(\"os.path.exists('notes/other.json')\")\n"
    )
    loads(root, {"tests/test_sample.py": script})
    part = dep_manifest.build(tmp_path / ".coverage", list((root / "inputs").glob("*.jsonl")), root, "c", "e")
    record = dep_manifest.unpack(json.loads(json.dumps(dep_manifest.pack(dep_manifest.merge([part], "c", "e")))))

    def left_out(path: str) -> set[str]:
        return {test.split("::")[1] for test in dep_manifest.plan(record, [(path, None, None)], "41")["tests"]}

    assert left_out("spare.json") == {"test_asks", "test_other"}
    assert left_out(appeared) == {"test_other"}
