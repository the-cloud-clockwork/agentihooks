import argparse
import hashlib
import http.client
import importlib.metadata
import io
import json
import platform
import re
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TOOLS = ("herdr", "claude", "codex")


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_artifact(name: str, artifact: dict, tools: dict) -> None:
    version = artifact.get("version", "")
    companion = artifact.get("companion")
    if companion is not None and (companion not in TOOLS or "version_output" in artifact):
        raise ValueError(f"invalid artifact lock: {name}")
    source = tools[companion] if companion else artifact
    if (
        not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        or not re.fullmatch(r"[a-f0-9]{64}", artifact.get("sha256") or "")
        or not artifact.get("url", "").startswith("https://")
        or version not in re.findall(r"[0-9]+\.[0-9]+\.[0-9]+", artifact["url"])
        or re.findall(r"[0-9]+\.[0-9]+\.[0-9]+", str(source.get("version_output"))) != [version]
    ):
        raise ValueError(f"invalid artifact lock: {name}")


def load_lock(path: Path, architecture: str) -> dict:
    lock = json.loads(path.read_text(encoding="utf-8"))
    if lock["schema_version"] != 1:
        raise ValueError("unsupported lock schema")
    if architecture not in lock["architectures"]:
        raise ValueError("unsupported architecture")
    if not re.fullmatch(
        r"(?:public\.ecr\.aws/docker/library/)?python:[^@]+@sha256:[a-f0-9]{64}",
        lock["base_image"],
    ):
        raise ValueError("base image requires a sha256 digest")
    if checksum(path.with_name("requirements.lock")) != lock["requirements_sha256"]:
        raise ValueError("Python requirements checksum mismatch")
    for name, artifact in lock["tools"].items():
        if "policy" in artifact:
            lock["tools"][name] = json.loads((path.parent / artifact["policy"]).read_text())["artifact"]
    for name in (*TOOLS, *sorted(set(lock["tools"]) - set(TOOLS))):
        validate_artifact(name, lock["tools"].get(name, {}), lock["tools"])
    return lock


DOWNLOAD_ATTEMPTS = 40
ATTEMPT_SECONDS = 120
FETCH_SECONDS = 900
COPY_TIMEOUT = 30
COPY_ATTEMPTS = 3


def read_body(name: str, source: str | urllib.request.Request, timeout: int, deadline: float, held: bytearray) -> None:
    with urllib.request.urlopen(source, timeout=timeout) as response:
        if getattr(response, "status", None) != 206:
            held.clear()
        while chunk := response.read1():
            held.extend(chunk)
            if time.monotonic() > deadline and getattr(response, "length", None) != 0:
                raise TimeoutError(f"download attempt passed its deadline: {name}")
        if left := getattr(response, "length", None):
            raise http.client.IncompleteRead(b"", left)


def rest_of(url: str, held: bytearray) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"Range": f"bytes={len(held)}-"} if held else {})


def is_locked(held: bytearray, artifact: dict[str, str]) -> bool:
    return hashlib.sha256(held).hexdigest() == artifact["sha256"]


def print_download(name: str, host: str, held: bytearray, started: float) -> None:
    print(f"{name}: {len(held)} bytes from {host} in {time.monotonic() - started:.1f} seconds", flush=True)


def fetch_copy(name: str, artifact: dict[str, str], give_up: float, held: bytearray) -> bool:
    host, _, repository = artifact["copy"].partition("/")
    started = time.monotonic()
    for attempt in range(COPY_ATTEMPTS):
        before = len(held)
        deadline = min(time.monotonic() + ATTEMPT_SECONDS, give_up)
        try:
            grant = bytearray()
            read_body(name, f"https://{host}/token?scope=repository:{repository}:pull", COPY_TIMEOUT, deadline, grant)
            blob = rest_of(f"https://{host}/v2/{repository}/blobs/sha256:{artifact['sha256']}", held)
            blob.add_unredirected_header("Authorization", f"Bearer {json.loads(grant)['token']}")
            read_body(name, blob, COPY_TIMEOUT, deadline, held)
            if not is_locked(held, artifact):
                held.clear()
                raise ValueError("checksum mismatch")
        except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
            if len(held) > before and attempt < COPY_ATTEMPTS - 1:
                continue
            spent = time.monotonic() - started
            print(
                f"{name}: no copy from {host} after {spent:.1f} seconds, {len(held)} bytes held,"
                f" using the public address: {error}",
                flush=True,
            )
            return False
        print_download(name, host, held, started)
        return True
    return False


def fetch_public(name: str, artifact: dict[str, str], give_up: float, held: bytearray) -> None:
    started = time.monotonic()
    for attempt in range(DOWNLOAD_ATTEMPTS):
        went_on = bool(held)
        source = rest_of(artifact["url"], held) if held else artifact["url"]
        try:
            read_body(name, source, 120, min(time.monotonic() + ATTEMPT_SECONDS, give_up), held)
        except (urllib.error.URLError, TimeoutError, http.client.IncompleteRead, ConnectionResetError) as error:
            if isinstance(error, urllib.error.HTTPError):
                transient = 500 <= error.code < 600 or (went_on and error.code == 416)
                if error.code == 416:
                    held.clear()
            elif isinstance(error, urllib.error.URLError):
                transient = isinstance(error.reason, (TimeoutError, ConnectionResetError))
            else:
                transient = True
            delay = min(2**attempt, 30)
            if not transient or attempt == DOWNLOAD_ATTEMPTS - 1 or time.monotonic() + delay > give_up:
                raise
            time.sleep(delay)
            continue
        if is_locked(held, artifact):
            print_download(name, urllib.parse.urlsplit(artifact["url"]).netloc, held, started)
            return
        held.clear()
        if not went_on:
            break
    raise ValueError(f"artifact checksum mismatch: {name}")


def fetch(name: str, artifact: dict[str, str], cache: Path | None) -> bytes:
    cached = cache / artifact["sha256"] if cache else None
    if cached and cached.is_file():
        payload = cached.read_bytes()
        if hashlib.sha256(payload).hexdigest() == artifact["sha256"]:
            return payload
    give_up = time.monotonic() + FETCH_SECONDS
    held = bytearray()
    if "copy" not in artifact or not fetch_copy(name, artifact, give_up, held):
        fetch_public(name, artifact, give_up, held)
    payload = bytes(held)
    if cached:
        cached.write_bytes(payload)
    return payload


def download_tools(lock: dict, cache: Path | None) -> None:
    with ThreadPoolExecutor() as pool:
        futures = [pool.submit(fetch, name, artifact, cache) for name, artifact in lock["tools"].items()]
    for future in futures:
        future.result()


def install_tools(lock: dict, destination: Path, cache: Path | None = None) -> None:
    binaries = {}
    for name, artifact in lock["tools"].items():
        payload = fetch(name, artifact, cache)
        if "member" in artifact:
            with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
                payload = archive.extractfile(artifact["member"]).read()
        binaries[name] = payload
    for name, payload in binaries.items():
        target = destination / name
        target.write_bytes(payload)
        target.chmod(0o755)
    tool_versions(lock, destination)


def tool_versions(lock: dict, destination: Path) -> dict:
    versions = {}
    for name, artifact in lock["tools"].items():
        if "companion" in artifact:
            result = subprocess.run([str(destination / name), "--help"], check=True, capture_output=True, text=True)
            usage = f"usage: {destination / name} " if name == "bwrap" else f"Usage: {name} "
            if not result.stdout.startswith(usage):
                raise ValueError(f"binary usage mismatch: {name}")
            versions[name] = f"{name} {artifact['version']} sha256:{checksum(destination / name)}"
        else:
            result = subprocess.run([str(destination / name), "--version"], check=True, capture_output=True, text=True)
            if result.stdout.strip() != artifact["version_output"]:
                raise ValueError(f"binary version mismatch: {name}")
            versions[name] = result.stdout.strip()
    return versions


def declared_inventory(path: Path, architecture: str) -> dict:
    lock = load_lock(path, architecture)
    return {
        "architecture": architecture,
        "base_image": lock["base_image"],
        "python": lock["python"],
        "debian_snapshot": lock["debian_snapshot"],
        "shell_packages": lock["shell_packages"],
        "tools": {name: artifact["version"] for name, artifact in lock["tools"].items()},
        "requirements_sha256": lock["requirements_sha256"],
        "lock_sha256": checksum(path),
    }


def observed_inventory(lock: dict, binaries: Path) -> dict:
    if platform.python_version() != lock["python"]:
        raise ValueError("Python version mismatch")
    packages = subprocess.run(
        ["dpkg-query", "-W", "-f=${Package}=${Version}\n"], check=True, capture_output=True, text=True
    ).stdout.splitlines()
    installed = dict(line.split("=", 1) for line in packages)
    if any(installed.get(name) != version for name, version in lock["shell_packages"].items()):
        raise ValueError("shell package version mismatch")
    return {
        "python": platform.python_version(),
        "tools": tool_versions(lock, binaries),
        "debian_packages": sorted(packages),
        "python_packages": sorted(f"{p.metadata['Name']}=={p.version}" for p in importlib.metadata.distributions()),
    }


def write_manifest(path: Path, architecture: str, source_revision: str, templates: Path) -> None:
    manifest = {
        "schema_version": 1,
        "package": "SV2-IMG-01",
        "source_revision": source_revision,
        "declared": declared_inventory(path, architecture),
        "observed": observed_inventory(load_lock(path, architecture), Path("/usr/local/bin")),
        "profile_templates": {
            str(p.relative_to(templates)): checksum(p) for p in sorted(templates.rglob("*")) if p.is_file()
        },
    }
    path.with_name("manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def report(path: Path) -> dict:
    manifest = json.loads(path.with_name("manifest.json").read_text(encoding="utf-8"))
    declared = declared_inventory(path, manifest["declared"]["architecture"])
    observed = observed_inventory(load_lock(path, declared["architecture"]), Path("/usr/local/bin"))
    if declared != manifest["declared"] or observed != manifest["observed"]:
        raise ValueError("installed inventory differs from build manifest")
    return {"package": "SV2-IMG-01", "worker_image_build_validation_failures": 0, "manifest": manifest}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("validate", "download", "install", "manifest", "report", "shell-packages"))
    parser.add_argument("--lock", type=Path, default=Path("/opt/swarm-node/versions.lock"))
    parser.add_argument("--architecture", default="amd64")
    parser.add_argument("--base-image")
    parser.add_argument("--source-revision", default="unknown")
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--copies")
    parser.add_argument("--tool", action="append", choices=TOOLS)
    parser.add_argument("--package", action="append")
    args = parser.parse_args()
    lock = load_lock(args.lock, args.architecture)
    if args.base_image is not None and args.base_image != lock["base_image"]:
        raise ValueError("base image differs from lock")
    if args.tool:
        lock = {**lock, "tools": {name: lock["tools"][name] for name in args.tool}}
    if args.package:
        if unlocked := sorted(set(args.package) - set(lock["shell_packages"])):
            parser.error(f"--package names packages the lock does not pin: {', '.join(unlocked)}")
        lock = {**lock, "shell_packages": {name: lock["shell_packages"][name] for name in args.package}}
    if args.copies:
        lock = {**lock, "tools": {name: {**tool, "copy": args.copies} for name, tool in lock["tools"].items()}}
    if args.action == "download":
        download_tools(lock, args.cache)
    elif args.action == "install":
        install_tools(lock, Path("/usr/local/bin"), args.cache)
    elif args.action == "manifest":
        write_manifest(args.lock, args.architecture, args.source_revision, Path("/opt/agentihooks/templates"))
    elif args.action == "report":
        print(json.dumps(report(args.lock), sort_keys=True))
    elif args.action == "shell-packages":
        print(" ".join(f"{name}={version}" for name, version in lock["shell_packages"].items()))


if __name__ == "__main__":
    main()
