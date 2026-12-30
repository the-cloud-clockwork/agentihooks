"""Compare a code file in the running service pods with the same file at a commit.

Reads only: one checksum in each running container of an agentihooks image."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import threading
from collections.abc import Callable

PACKAGES = "/opt/venv/lib/python3.12/site-packages"
IMAGE = "agentihooks"
NAMESPACE = "agentihooks-swarm"
TIMEOUT_SECONDS = 20
DIGEST = re.compile(r"[0-9a-f]{64}")
FILE = r"(?:\w[\w.-]*/)*\w[\w.-]*"
COMMIT = r"\w[\w./~^-]*"
NAME = r"[a-z0-9][a-z0-9.-]*"


def matching(pattern: str) -> Callable[[str], str]:
    def value(text: str) -> str:
        if not re.fullmatch(pattern, text, re.ASCII):
            raise argparse.ArgumentTypeError(f"not accepted: {text!r}")
        return text

    return value


def run(command: list[str], *, max_bytes: int | None = None) -> subprocess.CompletedProcess[bytes]:
    try:
        if max_bytes is None:
            return subprocess.run(command, capture_output=True, timeout=TIMEOUT_SECONDS, check=False)
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            timer = threading.Timer(TIMEOUT_SECONDS, process.kill)
            timer.daemon = True
            timer.start()
            try:
                assert process.stdout is not None
                content = process.stdout.read(max_bytes + 1)
                if len(content) > max_bytes:
                    process.kill()
                    process.wait()
                    return subprocess.CompletedProcess(command, 1, b"", b"native output exceeds the read limit")
                return subprocess.CompletedProcess(command, process.wait(), content, b"")
            finally:
                timer.cancel()
                timer.join()
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(command, 1, b"", str(error).encode())


def _output(command: list[str]) -> bytes:
    done = run(command)
    if done.returncode:
        raise ValueError(done.stderr.decode(errors="replace").strip() or f"{command[0]} failed")
    return done.stdout


def containers(namespace: str, pod: str | None) -> list[tuple[str, str]]:
    """The pod and container names of each running agentihooks image, only of the named pod when one is given."""
    selector = ["--field-selector", "status.phase=Running", "-o", "json"]
    listed = json.loads(_output(["kubectl", "get", "pods", "-n", namespace, *selector]))
    return [
        (item["metadata"]["name"], container["name"])
        for item in listed["items"]
        if pod in (None, item["metadata"]["name"])
        for container in item["spec"]["containers"]
        if IMAGE in container["image"]
    ]


def _state(namespace: str, pod: str, container: str, file: str, wanted: str) -> tuple[str, str]:
    """The state of the file in one container, and why when it could not be read."""
    path = f"{PACKAGES}/{file}"
    done = run(["kubectl", "exec", pod, "-n", namespace, "-c", container, "--", "sha256sum", path])
    error = " ".join(done.stderr.decode(errors="replace").split())
    if done.returncode:
        return ("absent", "") if f"sha256sum: {path}: No such file" in error else ("unread", error)
    found = done.stdout.decode(errors="replace").partition(" ")[0]
    if not DIGEST.fullmatch(found):
        return "unread", "no checksum in the answer"
    return ("same" if found == wanted else "differs"), ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks pod-code", description=__doc__)
    parser.add_argument("file", type=matching(FILE), help="Path in the repository, such as scripts/hub/admission.py")
    parser.add_argument("--commit", type=matching(COMMIT), required=True, help="Commit of the current checkout")
    parser.add_argument("--namespace", type=matching(NAME), default=NAMESPACE)
    parser.add_argument("--pod", type=matching(NAME), help="Read only this pod")
    args = parser.parse_args(argv)
    try:
        wanted = hashlib.sha256(_output(["git", "cat-file", "blob", f"{args.commit}:{args.file}"])).hexdigest()
        selected = containers(args.namespace, args.pod)
    except (ValueError, KeyError, TypeError) as error:
        print(f"pod-code: nothing read: {error}", file=sys.stderr)
        return 2
    if not selected:
        print(f"pod-code: no running container of an agentihooks image in {args.namespace}", file=sys.stderr)
        return 2
    states: set[str] = set()
    for pod, container in selected:
        state, why = _state(args.namespace, pod, container, args.file, wanted)
        states.add(state)
        print(f"{state}  {pod}/{container}" + (f"  {why}" if why else ""))
    if states & {"differs", "absent"}:
        return 1
    return 2 if "unread" in states else 0
