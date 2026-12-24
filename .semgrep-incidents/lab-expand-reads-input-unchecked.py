import json
from collections.abc import Callable
from dataclasses import dataclass

from scripts.ci_lab import lab_inputs
from scripts.ci_lab.intake import GradeRequest


@dataclass
class Unchecked:
    _git: Callable[..., str]

    def expand(self, request: GradeRequest, tree: dict[str, str]) -> object:
        # ruleid: lab-expand-reads-input-unchecked
        workflow = self._git(request.repo, "show", f"{request.base}:.github/workflows/test.yml")
        # ruleid: lab-expand-reads-input-unchecked
        registry = json.loads(self._git(request.repo, "show", f"{request.base}:.github/input-keys.json"))
        return workflow, registry


@dataclass
class CheckedLate:
    _git: Callable[..., str]

    def expand(self, request: GradeRequest, tree: dict[str, str]) -> object:
        # ruleid: lab-expand-reads-input-unchecked
        workflow = self._git(request.repo, "show", f"{request.base}:.github/workflows/test.yml")
        lab_inputs.require(request, request.base, tree)
        # ok: lab-expand-reads-input-unchecked
        return workflow, self._git(request.repo, "show", f"{request.base}:delivery.yaml")


@dataclass
class Checked:
    _git: Callable[..., str]

    def expand(self, request: GradeRequest, tree: dict[str, str]) -> object:
        lab_inputs.require(request, request.base, tree)
        # ok: lab-expand-reads-input-unchecked
        workflow = self._git(request.repo, "show", f"{request.base}:.github/workflows/test.yml")
        if request.tier:
            # ok: lab-expand-reads-input-unchecked
            return workflow, json.loads(self._git(request.repo, "show", f"{request.base}:delivery.yaml"))
        return workflow

    def static_jobs(self, repo: str, dev: str) -> str:
        # ok: lab-expand-reads-input-unchecked
        return self._git(repo, "show", f"{dev}:.github/workflows/test.yml")
