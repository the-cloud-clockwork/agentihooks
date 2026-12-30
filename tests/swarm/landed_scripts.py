"""GitHub answered from memory for a landing that changed scripts: its files, its tree and the runs that hold it."""

import base64
import io
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import yaml

from scripts.swarm.store import SwarmError

SHA = "a" * 40
LATER = "b" * 40
EARLIER = "c" * 40
ROOT = Path(__file__).resolve().parents[2]
SEEN = (".github", "deploy", "docker", "hooks", "profiles", "scripts")


def checkout(*without: str) -> dict[str, str]:
    """The files git tracks in this checkout that can start a script, less the ones left out."""
    found: dict[str, str] = {}
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True)
    for name in listed.stdout.split("\0"):
        folder, inside, _ = name.partition("/")
        if name in without or (inside and folder not in SEEN) or not (ROOT / name).is_file():
            continue
        try:
            found[name] = (ROOT / name).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
    return found


def step_of(workflow: str, starts: str) -> str:
    """The name of the step of a workflow of this checkout whose command holds a text."""
    body = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
    steps = [step for job in body["jobs"].values() for step in job.get("steps", [])]
    return next(step["name"] for step in steps if starts in step.get("run", ""))


class GitHub:
    def __init__(self, sources: dict[str, str], workflow: str, job: str, *steps: str) -> None:
        self.sources, self.workflow = sources, workflow
        self.changed: list[str] = []
        self.first: list[str] = []
        self.rows: dict[str, dict[str, str]] = {}
        self.before: dict[str, str] = {}
        self.jobs: list[dict[str, Any]] = [
            {"id": 8, "name": job, "conclusion": "success", "steps": [_step(name) for name in steps]}
        ]
        self.run: dict[str, Any] = {
            "id": 7,
            "created_at": "2026-12-28T16:00:00Z",
            "head_sha": LATER,
            "head_branch": "dev",
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "failure",
            "run_attempt": 1,
        }
        self.comparison = "ahead"
        self.truncated = self.gone = False
        self.reads: list[str] = []
        self.unlisted: list[str] = []
        self.archives = 0

    def read(self, path: str) -> Any:
        self.reads.append(path)
        resource = path.partition("?")[0]
        if "/git/trees/" in path:
            rows = [{"path": name, "type": "blob", "sha": name, "mode": "100644"} for name in self.sources]
            return {"tree": rows, "truncated": self.truncated}
        if "/git/blobs/" in path:
            text = self.sources[path.partition("/git/blobs/")[2]]
            return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        if "/contents/" in resource:
            return self._content(resource.partition("/contents/")[2], path.partition("?ref=")[2])
        if resource.endswith(f"/commits/{SHA}"):
            return {"files": [{"filename": name, **self.rows.get(name, {})} for name in self.changed]}
        if resource.endswith(f"/commits/{EARLIER}"):
            return {"files": [{"filename": name, **self.rows.get(name, {})} for name in self.first]}
        if resource.endswith("/commits"):
            own = [SHA, *([EARLIER] if self.first else [])]
            return [{"sha": sha, "commit": {"message": "task t1"}} for sha in own]
        if "/compare/" in path:
            return {"status": self.comparison}
        if "/actions/workflows/" in path:
            held = f"/{self.workflow}/runs" in path and f"head_sha={SHA}" not in path
            return {"workflow_runs": [self.run] if held else []}
        if resource.endswith("/jobs"):
            return {"jobs": self.jobs}
        if resource.endswith("/artifacts"):
            return {"artifacts": []}
        raise AssertionError(path)

    def _content(self, name: str, ref: str) -> dict[str, str]:
        """A file at a commit, or at the commit before it when the ref ends in a caret."""
        held = self.before if ref.endswith("%5E") else self.sources
        if name not in held:
            raise SwarmError(f"gh: Not Found {name}")
        return {"encoding": "base64", "content": base64.b64encode(held[name].encode()).decode()}

    def download(self, reader: Any, path: str, *, deadline: Any) -> bytes:
        assert f"/tarball/{SHA}" in path
        if self.gone:
            raise SwarmError("gh: timed out")
        self.archives += 1
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w") as archive:
            for name, text in self.sources.items():
                if name in self.unlisted:
                    continue
                entry = tarfile.TarInfo(f"o-r-{SHA[:7]}/{name}")
                entry.size = len(text.encode())
                archive.addfile(entry, io.BytesIO(text.encode()))
        return packed.getvalue()


def _step(name: str) -> dict[str, str]:
    return {"name": name, "conclusion": "success"}
