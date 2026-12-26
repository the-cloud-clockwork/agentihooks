import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.swarm_v2 import worker_image
from tests.carried_jobs import carried

ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / "docker/swarm-node"
REPOSITORY = "ghcr.io/the-cloud-clockwork/agentihooks-worker-base"
API = "https://ghcr.io/v2/the-cloud-clockwork/agentihooks-worker-base"
CURL = """
import hashlib, json, os, sys
from pathlib import Path
store = Path(os.environ["STORE"])
args = sys.argv[1:]
url = next(arg for arg in args if arg.startswith("https://"))
given = lambda flag: args[args.index(flag) + 1] if flag in args else None
config = sys.stdin.read() if "-K" in args else ""
method = "HEAD" if "-I" in args else "PUT" if "-T" in args else given("-X") or "GET"
with (store / "calls").open("a") as calls:
    print(method, url, file=calls)
api = os.environ["API"]
if url.startswith("https://ghcr.io/token?"):
    writes = url.endswith(":pull,push")
    if writes and config.strip() != 'user = "octocat:job-token"':
        sys.exit(22)
    print(json.dumps({"token": "write" if writes else "read"}))
    sys.exit(0)
wanted = "write" if method in ("POST", "PUT") else "read"
if config.strip() != f'header = "Authorization: Bearer {wanted}"':
    sys.exit(22)
name = url.split("?")[0].rsplit("/", 1)[1].replace(":", "-")
if method == "HEAD":
    sys.exit(0 if (store / name).exists() and not os.environ["PRIVATE"] else 22)
if method == "POST":
    print("HTTP/2 202\\r\\nlocation: " + api.removeprefix("https://ghcr.io") + "/blobs/upload/1?state=a\\r\\n\\r")
elif "-T" in args:
    body = Path(given("-T")).read_bytes()
    digest = url.split("&digest=")[1]
    if "sha256:" + hashlib.sha256(body).hexdigest() != digest:
        sys.exit(22)
    (store / digest.replace(":", "-")).write_bytes(body)
else:
    (store / name).write_bytes(Path(given("--data-binary")[1:]).read_bytes())
"""
DOWNLOAD = """
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
(Path(os.environ["STORE"]) / "download").write_text(json.dumps(args))
cache = Path(args[args.index("--cache") + 1])
for digest, text in json.loads(os.environ["TOOLS"]).items():
    (cache / digest).write_text(text)
"""


def copy_tools(tmp_path: Path, private: str = "") -> tuple[subprocess.CompletedProcess[str], Path, dict[str, str]]:
    commands, inputs, store = tmp_path / "bin", tmp_path / "docker/swarm-node", tmp_path / "store"
    for folder in (commands, inputs, store):
        folder.mkdir(parents=True, exist_ok=True)
    for name, body in (("curl", CURL), ("python3", DOWNLOAD)):
        (commands / name).write_text(f"#!{sys.executable}\n{body}")
        (commands / name).chmod(0o755)
    for name in ("copy-tools.sh", "base-copy.sh"):
        (inputs / name).write_text((INPUTS / name).read_text())
    tools = {hashlib.sha256(text.encode()).hexdigest(): text for text in ("herdr", "claude", "codex")}
    herdr, claude, codex = tools
    lock = {
        "base_image": "python@sha256:" + "b" * 64,
        "tools": {"herdr": {"policy": "herdr.json"}, "claude": {"sha256": claude}, "codex": {"sha256": codex}},
    }
    (inputs / "versions.lock").write_text(json.dumps(lock))
    (inputs / "herdr.json").write_text(json.dumps({"artifact": {"sha256": herdr}}))
    result = subprocess.run(
        ["bash", str(inputs / "copy-tools.sh")],
        env={
            "PATH": f"{commands}:{os.environ['PATH']}",
            "TMPDIR": str(tmp_path),
            "STORE": str(store),
            "API": API,
            "TOOLS": json.dumps(tools),
            "PRIVATE": private,
            "GITHUB_ACTOR": "octocat",
            "GITHUB_TOKEN": "job-token",
        },
        text=True,
        capture_output=True,
        timeout=30,
    )
    return result, store, tools


@pytest.mark.feature("worker-tools-registry-copy")
def test_the_locked_tools_are_uploaded_under_one_manifest_keyed_by_their_checksums(tmp_path: Path) -> None:
    result, store, tools = copy_tools(tmp_path)
    assert result.returncode == 0, result.stderr
    for digest, text in tools.items():
        assert (store / f"sha256-{digest}").read_text() == text
    tag = "tools-" + hashlib.sha256("".join(f"{digest}\n" for digest in sorted(tools)).encode()).hexdigest()
    manifest = json.loads((store / tag).read_text())
    assert manifest["layers"] == [
        {"mediaType": "application/octet-stream", "digest": f"sha256:{digest}", "size": len(tools[digest])}
        for digest in sorted(tools)
    ]
    assert (store / manifest["config"]["digest"].replace(":", "-")).read_text() == "{}"
    download = json.loads((store / "download").read_text())
    assert download[1] == "download"
    assert download[-2:] == ["--copies", REPOSITORY]
    assert "job-token" not in result.stdout + result.stderr + (store / "calls").read_text()


@pytest.mark.feature("worker-tools-registry-copy")
def test_a_present_tools_copy_is_left_alone(tmp_path: Path) -> None:
    assert copy_tools(tmp_path)[0].returncode == 0
    store = tmp_path / "store"
    for name in ("calls", "download"):
        (store / name).unlink()
    result, _, _ = copy_tools(tmp_path)
    assert result.returncode == 0, result.stderr
    assert not (store / "download").exists()
    assert {line.split()[0] for line in (store / "calls").read_text().splitlines()} == {"GET", "HEAD"}


@pytest.mark.feature("worker-tools-registry-copy")
def test_a_tools_copy_anonymous_reads_cannot_open_fails_the_job(tmp_path: Path) -> None:
    result, _, _ = copy_tools(tmp_path, private="yes")
    assert result.returncode == 1
    assert "make the package public" in result.stderr


@pytest.mark.feature("worker-tools-registry-copy")
def test_every_locked_tool_is_named_by_the_copy_and_read_from_its_repository() -> None:
    lock = json.loads((INPUTS / "versions.lock").read_text())
    named = {tool["sha256"] for tool in lock["tools"].values() if "sha256" in tool}
    named.add(json.loads((INPUTS / "herdr.json").read_text())["artifact"]["sha256"])
    resolved = worker_image.load_lock(INPUTS / "versions.lock", "amd64")["tools"].values()
    assert named == {tool["sha256"] for tool in resolved}
    assert f"copy_repository={REPOSITORY}\n" in (INPUTS / "base-copy.sh").read_text()
    assert f"--copies {REPOSITORY}\n" in (INPUTS / "Dockerfile").read_text()


@pytest.mark.feature("controller-herdr-registry-copy")
def test_the_controller_image_reads_herdr_from_the_registry_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    (line,) = [line for line in (ROOT / "Dockerfile").read_text().splitlines() if "install --tool herdr" in line]
    arguments = shlex.split(line.replace("$TARGETARCH", "amd64"))[2:]
    installed: list[dict] = []
    monkeypatch.setattr(worker_image, "install_tools", lambda lock, *_: installed.append(lock["tools"]))
    monkeypatch.setattr(sys, "argv", [*arguments, "--lock", str(INPUTS / "versions.lock")])
    worker_image.main()
    artifact = json.loads((INPUTS / "herdr.json").read_text())["artifact"]
    assert installed == [{"herdr": {**artifact, "copy": REPOSITORY}}]


@pytest.mark.feature("worker-tools-registry-copy")
def test_dev_copies_the_locked_tools_whenever_a_lock_changes() -> None:
    workflow = carried(yaml.safe_load((ROOT / ".github/workflows/swarm-node-base.yml").read_text()))
    assert {
        "docker/swarm-node/versions.lock",
        "docker/swarm-node/copy-tools.sh",
        "scripts/packaging/herdr.json",
    } <= set(workflow[True]["push"]["paths"])
    (job,) = workflow["jobs"].values()
    step = [step for step in job["steps"] if "run" in step][1]
    assert step["run"] == "bash docker/swarm-node/copy-tools.sh"
    assert step["env"] == {"GITHUB_TOKEN": "${{ github.token }}"}
