import pytest

from hooks.context import kubectl_mutation_guard as guard
from scripts.feature_checks.registered import deploy_guard_reads_heredoc_text as fresh

pytestmark = pytest.mark.feature("deploy-guard-reads-heredoc-text")


@pytest.mark.feature("deploy-guard-reads-heredoc-text")
def test_fresh_check_accepts_notes_and_refuses_deployments() -> None:
    assert fresh.check()


@pytest.mark.parametrize("note", fresh.NOTES)
@pytest.mark.feature("deploy-guard-reads-heredoc-text")
def test_fresh_check_detects_a_note_refusal(monkeypatch: pytest.MonkeyPatch, note: str) -> None:
    grade = guard.check_kubectl_mutation_command
    monkeypatch.setattr(
        guard, "check_kubectl_mutation_command", lambda command: "helm-deploy" if command == note else grade(command)
    )
    assert not fresh.check()


@pytest.mark.parametrize("verb", ["upgrade", "install", "rollback"])
@pytest.mark.parametrize("form", fresh.FORMS)
@pytest.mark.feature("deploy-guard-reads-heredoc-text")
def test_fresh_check_detects_a_lost_deployment_refusal(monkeypatch: pytest.MonkeyPatch, verb: str, form: str) -> None:
    grade = guard.check_kubectl_mutation_command
    deploy = form.format(deploy=f"helm --namespace sandbox --kube-context lab {verb} release chart")
    monkeypatch.setattr(
        guard, "check_kubectl_mutation_command", lambda command: None if command == deploy else grade(command)
    )
    assert not fresh.check()
