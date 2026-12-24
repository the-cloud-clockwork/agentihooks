import json

from scripts.ci_lab import lab_inputs
from scripts.ci_lab.intake import GradeRequest


class Reader:
    def _git(self, mirror: str, *argv: str) -> str:
        return " ".join((mirror, *argv))


class Unchecked(Reader):
    def expand(self, request: GradeRequest, tree: dict[str, str]) -> object:
        # ruleid: lab-expand-reads-input-unchecked
        workflow = self._git(request.repo, "show", f"{request.base}:.github/workflows/test.yml")
        # ruleid: lab-expand-reads-input-unchecked
        registry = json.loads(self._git(request.repo, "show", f"{request.base}:.github/input-keys.json"))
        return workflow, registry


class CheckedLate(Reader):
    def expand(self, request: GradeRequest, tree: dict[str, str]) -> object:
        # ruleid: lab-expand-reads-input-unchecked
        workflow = self._git(request.repo, "show", f"{request.base}:.github/workflows/test.yml")
        lab_inputs.require(request, request.base, tree)
        # ok: lab-expand-reads-input-unchecked
        return workflow, self._git(request.repo, "show", f"{request.base}:delivery.yaml")


class Checked(Reader):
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
