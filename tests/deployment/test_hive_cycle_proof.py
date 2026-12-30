"""The hive cycle proof makes and removes one hive by the two commands of the reproducible hive page, each step timed."""

import importlib.util
import re
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from scripts.hive import auth, create_github, create_render

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
CYCLE = ROOT / "deploy/worker/cycle"
SCRIPT = (ROOT / "deploy/worker/kind-cycle.sh").read_text()
REPO = "o/gitops"
HIVE = create_render.Hive("hive-jk92", "k8s/agentihooks-hive-hive-jk92", 2222, "worker-001", "192.0.2.10")


def _times() -> ModuleType:
    """The timing table script of the cycle, which stands outside the package."""
    spec = importlib.util.spec_from_file_location("cycle_times", CYCLE / "times.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def gitops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> create_github.Run:
    """The gh calls of the two commands, answered by the stand-in."""
    monkeypatch.setenv("CYCLE_GITOPS", str(tmp_path / "gitops"))
    monkeypatch.setenv("CYCLE_TEMPLATE", str(CYCLE / "hive-template.yaml"))

    def run(argv: list[str], **given: object) -> subprocess.CompletedProcess[str]:
        assert argv[0] == "gh"
        return subprocess.run([sys.executable, str(CYCLE / "gh"), *argv[1:]], **given)  # type: ignore[call-overload]

    return run


@pytest.mark.feature("hive-cycle-proof")
def test_the_cycle_runs_the_two_commands_unchanged_on_the_hive_it_created() -> None:
    page = (ROOT / "docs/reference/reproducible-hive.md").read_text()
    made = re.search(r'^make="(.+)"$', SCRIPT, re.M)
    assert made is not None
    assert made[1] == "agentihooks hive create --node $node --max-agents $agents"
    assert "\nagentihooks hive create --node <kubernetes node> --max-agents <N>\n" in page
    commands = re.findall(r'^workstation "(\$make(?: --dry-run)?|agentihooks hive remove \$name)"', SCRIPT, re.M)
    assert commands == ["$make --dry-run", "$make", "$make", "agentihooks hive remove $name", "$make"]


@pytest.mark.feature("hive-cycle-proof")
def test_the_cycle_runs_only_when_it_is_asked_for() -> None:
    inputs = yaml.safe_load((ROOT / ".github/workflows/hive-worker.yml").read_text())[True]["workflow_dispatch"][
        "inputs"
    ]
    assert inputs["cycle"]["default"] is False
    assert "if [[ ${HIVE_CYCLE:-false} == true ]]" in (ROOT / "deploy/worker/kind-proof.sh").read_text()


@pytest.mark.feature("hive-cycle-proof")
def test_a_hive_lands_in_the_stand_in_repository_and_leaves_it_by_pull_requests(gitops: create_github.Run) -> None:
    template = create_github.read(gitops, REPO, create_render.TEMPLATE_PATH, "dev")
    files = create_render.render(template, HIVE)
    assert not set(files) & create_github.tree(gitops, REPO, "dev")

    made = create_github.open_pr(gitops, REPO, "dev", HIVE.name, files, "Add worker hive")
    assert create_github.open_heads(gitops, REPO) == {HIVE.name}
    assert create_github.pr_state(gitops, made) == "OPEN"
    assert create_github.queued(gitops, REPO, "dev") is False
    assert create_github.required_checks(gitops, REPO, "dev") == []
    assert create_github.merge(gitops, made) is False
    create_github.squash(gitops, made)
    assert create_github.pr_state(gitops, made) == "MERGED"
    assert set(files) <= create_github.tree(gitops, REPO, "dev")

    gone = create_github.open_pr(gitops, REPO, "dev", f"remove-{HIVE.name}", dict.fromkeys(files), "Remove worker hive")
    assert create_github.checks_passed(gitops, gone) is True
    create_github.squash(gitops, gone)
    assert create_github.tree(gitops, REPO, "dev") == {create_render.TEMPLATE_PATH}


@pytest.mark.feature("hive-cycle-proof")
def test_the_stand_in_refuses_a_call_it_does_not_know(gitops: create_github.Run) -> None:
    with pytest.raises(auth.HiveError, match="the stand in does not answer"):
        create_github.gh(gitops, ["release", "list", "-R", REPO])


@pytest.mark.feature("hive-cycle-proof")
def test_every_file_of_the_cycle_hive_is_valid_yaml_in_its_own_namespace() -> None:
    files = create_render.render((CYCLE / "hive-template.yaml").read_text(), HIVE)
    documents = {path: list(yaml.safe_load_all(text)) for path, text in files.items()}
    [application] = documents["k8s/argocd/apps/hive-jk92.yaml"]
    assert application["spec"]["destination"] == {"namespace": HIVE.name}
    owned = [one for path, held in documents.items() if "/manifests/" in path for one in held]
    assert {one["metadata"].get("namespace", one["metadata"]["name"]) for one in owned} == {HIVE.name}


@pytest.mark.feature("hive-cycle-proof")
def test_cycle_hub_bounds_memory_and_scopes_service_account_tokens() -> None:
    documents = list(yaml.safe_load_all((CYCLE / "hub.yaml").read_text()))
    pods = {
        one["metadata"]["name"]: one["spec"]["template"]["spec"] if one["kind"] == "Deployment" else one["spec"]
        for one in documents
        if one["kind"] in {"Deployment", "Pod"}
    }
    assert set(pods) == {"openbao", "postgres", "workstation"}
    for name, pod in pods.items():
        for container in pod["containers"]:
            resources = container["resources"]
            request = resources["requests"]["memory"]
            limit = resources["limits"]["memory"]
            units = {"Mi": 1, "Gi": 1024}
            assert 0 < int(request[:-2]) * units[request[-2:]] <= int(limit[:-2]) * units[limit[-2:]]
        if name != "workstation":
            assert pod["automountServiceAccountToken"] is False
    workstation = pods["workstation"]
    assert workstation.get("automountServiceAccountToken", True) is True
    account_name = workstation["serviceAccountName"]
    assert account_name != "default"
    [account] = [one for one in documents if one["kind"] == "ServiceAccount"]
    assert account["metadata"] == {"name": account_name, "namespace": "workstation"}
    [binding] = [one for one in documents if one["kind"] == "ClusterRoleBinding"]
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": account_name, "namespace": "workstation"}]
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "ClusterRole",
        "name": "cluster-admin",
    }


@pytest.mark.feature("hive-cycle-proof")
def test_the_table_times_each_step_from_the_one_before_it() -> None:
    marks = [
        (100, "command: agentihooks hive create"),
        (200, "command: agentihooks hive remove hive-jk92"),
        (260, "gone"),
    ]
    lines = [
        (110, "hive create hive-jk92: invite: invited"),
        (150, "hive create hive-jk92: engineer: engineer@1-1 in cycle works on the hive"),
        (230, "hive remove hive-jk92: drain: drained"),
        (231, "hive remove hive-jk92: herdr: removed"),
        (232, "hive remove hive-jk92: herdr: removed the host key"),
    ]
    assert _times().table(marks, lines) == [
        "hive hive-jk92",
        "command | step | ended | seconds",
        "create | invite | 1970-01-01T00:01:50Z | 10",
        "create | engineer | 1970-01-01T00:02:30Z | 40",
        "remove | drain | 1970-01-01T00:03:50Z | 30",
        "remove | herdr | 1970-01-01T00:03:52Z | 2",
        "hive create took 50 seconds",
        "hive remove took 32 seconds",
        "from the create command to the hive gone: 160 seconds",
    ]


@pytest.mark.feature("hive-cycle-proof")
def test_the_table_refuses_a_cycle_of_two_hives() -> None:
    marks = [(1, "command: agentihooks hive create"), (2, "command: agentihooks hive remove hive-ab23")]
    lines = [(1, "hive create hive-jk92: invite: x"), (2, "hive remove hive-ab23: drain: y")]
    with pytest.raises(ValueError, match="one cycle names one hive"):
        _times().table(marks, lines)


@pytest.fixture
def cycle_engineer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    loader = SourceFileLoader("cycle_engineer", str(CYCLE / "claude"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.setattr(module, "LOG", tmp_path / "engineer.log")
    return module


@pytest.mark.feature("hive-cycle-proof")
def test_the_cycle_engineer_fails_when_its_handoff_command_is_refused(cycle_engineer: ModuleType) -> None:
    with pytest.raises(subprocess.CalledProcessError) as refused:
        cycle_engineer._run([sys.executable, "-c", "raise SystemExit(1)"])
    assert refused.value.returncode == 1


@pytest.mark.feature("hive-cycle-proof")
@pytest.mark.parametrize("document", ["", "a different handoff"])
def test_the_cycle_successor_refuses_a_missing_or_different_document(
    cycle_engineer: ModuleType, monkeypatch: pytest.MonkeyPatch, document: str
) -> None:
    row = {"successor": "new", "task": "t1", "handoff": document}
    monkeypatch.setattr(cycle_engineer, "connect", lambda: None)
    monkeypatch.setattr(cycle_engineer.transfers, "list_transfers", lambda store, slug: [row])
    with pytest.raises(ValueError, match="did not receive"):
        cycle_engineer._receive("cycle", "new", "t1")
