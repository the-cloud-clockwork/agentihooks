from __future__ import annotations

import io
import json
import secrets
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import progress_email, store
from scripts.swarm.store import RedisStore
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


@dataclass
class MailLab:
    monkeypatch: pytest.MonkeyPatch
    store: RedisStore
    mail: Path
    report: Path
    now: float = 1_798_800_000.0

    def command(self, action: str = "review-save") -> str:
        return shlex.join(
            ["agentihooks", "progress-email", action, "repo", "--mail", str(self.mail), "--report", str(self.report)]
        )

    def hook(self, reader: str = "child", *, session: str | None = None) -> dict[str, Any] | None:
        from hooks.context import progress_email_review

        return progress_email_review.pretool(
            {
                "tool_name": "Bash",
                "tool_input": {"command": self.command()},
                "session_id": session or reader or "writer-thread",
                "agent_id": reader,
                "cwd": str(self.mail.parent),
            }
        )

    def save(self, thread: str = "child", *, proof: str = "", extra: dict[str, Any] | None = None) -> dict[str, Any]:
        self.monkeypatch.setenv("CODEX_THREAD_ID", thread)
        facts = {"facts": [{"fact": "three left", "verdict": "right", "looked_at": "live store"}], **(extra or {})}
        self.monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(facts)))
        argv = shlex.split(self.command())[2:]
        if proof:
            argv += ["--review-proof", proof]
        assert progress_email.main(argv) == 0
        record = progress_email.read(self.store, "repo", Path.home())
        assert record is not None
        return dict(record["review"] or {})

    def errors(self, review: dict[str, Any]) -> list[str]:
        digest = progress_email.mail_digest(json.loads(self.mail.read_text()))
        return progress_email.review_errors(review, digest, self.now)


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> MailLab:
    memory = RedisStore(StoreDouble())
    monkeypatch.setattr(store, "connect", lambda: memory)
    monkeypatch.setattr(progress_email, "may_send", lambda _store: True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "writer")
    monkeypatch.setenv("CODEX_THREAD_ID", "writer-thread")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    result = MailLab(monkeypatch, memory, tmp_path / "mail.json", tmp_path / "report.json")
    monkeypatch.setattr(progress_email, "server_now", lambda _store: result.now)
    document = {
        "body": {
            "content": [
                {
                    "paragraph": {
                        "paragraphStyle": {"namedStyleType": "HEADING_1"},
                        "elements": [{"textRun": {"content": "What is left updated 2027-01-01T10:40:00Z"}}],
                    }
                }
            ]
        }
    }
    result.now = progress_email.left_time(document) or result.now
    progress_email.save_copy(memory, "repo", {"saved_at": result.now, "by": "master", "document": document})
    result.mail.write_text(json.dumps({"subject": "status", "html": "<p>three left</p>", "text": "three left"}))
    result.report.write_text(
        json.dumps(
            {
                "repo": "repo",
                "doc_at": result.now,
                "left_at": result.now,
                "doc": {"left": 3},
                "details": [{"sha": "a1"}],
            }
        )
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"enabled": True, "cadence_hours": 4})))
    assert progress_email.main(["settings", "repo"]) == 0
    assert progress_email.main(["lock", "repo"]) == 0
    return result


@pytest.mark.feature("progress-email-review-gate")
def test_helper_review_uses_the_harness_reading_session(lab: MailLab) -> None:
    lab.hook()
    review = lab.save()
    assert review["reviewer"] == "child"
    assert lab.errors(review) == []


@pytest.mark.feature("progress-email-review-gate")
def test_rendering_session_cannot_review_its_own_mail(lab: MailLab) -> None:
    lab.hook("", session="writer-thread")
    assert "the writer cannot review the mail" in lab.errors(lab.save("writer-thread"))


@pytest.mark.feature("progress-email-review-gate")
def test_typed_reviewer_and_proof_fields_do_not_make_a_helper(lab: MailLab) -> None:
    review = lab.save("writer-thread", extra={"reviewer": "child", "_reading": {"agent_id": "child"}})
    assert "the writer cannot review the mail" in lab.errors(review)


@pytest.mark.feature("progress-email-review-gate")
def test_a_changed_command_name_does_not_change_the_hook_identity(lab: MailLab) -> None:
    lab.hook("", session="writer-thread")
    lab.monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "invented-reader")
    assert "the writer cannot review the mail" in lab.errors(lab.save("writer-thread"))


@pytest.mark.feature("progress-email-review-gate")
@pytest.mark.parametrize("reference", ["", "typed"])
def test_a_changed_name_without_a_receipt_is_still_the_writing_session(lab: MailLab, reference: str) -> None:
    lab.monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "invented-reader")
    assert "the writer cannot review the mail" in lab.errors(lab.save("writer-thread", proof=reference))


@pytest.mark.feature("progress-email-review-gate")
def test_a_changed_name_without_any_reading_session_is_unproven(lab: MailLab) -> None:
    lab.monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "invented-reader")
    assert "the reading session is unproven" in lab.errors(lab.save("", proof="typed"))


@pytest.mark.feature("progress-email-review-gate")
def test_a_compound_command_cannot_hide_a_changed_writer_name(lab: MailLab) -> None:
    from hooks.context import progress_email_review

    assert (
        progress_email_review.pretool(
            {
                "tool_name": "Bash",
                "tool_input": {"command": f"{lab.command()}; echo done"},
                "session_id": "writer-thread",
            }
        )
        is None
    )
    lab.monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "invented-reader")
    assert "the writer cannot review the mail" in lab.errors(lab.save("writer-thread"))


@pytest.mark.feature("progress-email-review-gate")
def test_codex_thread_identity_does_not_require_a_target_variable(lab: MailLab) -> None:
    lab.monkeypatch.delenv("AGENTIHOOKS_TARGET")
    assert progress_email.reading_session() == "writer-thread"


@pytest.mark.parametrize("delay", [120.001, -1.0])
@pytest.mark.feature("progress-email-review-gate")
def test_helper_receipt_expires_on_the_store_clock(lab: MailLab, delay: float) -> None:
    lab.hook()
    lab.now += delay
    assert "the writer cannot review the mail" in lab.errors(lab.save())


@pytest.mark.feature("progress-email-review-gate")
def test_helper_receipt_is_consumed_once(lab: MailLab) -> None:
    lab.hook()
    assert lab.errors(lab.save()) == []
    assert "the writer cannot review the mail" in lab.errors(lab.save())


@pytest.mark.feature("progress-email-review-gate")
def test_another_thread_cannot_use_the_helper_receipt(lab: MailLab) -> None:
    lab.hook()
    assert "the writer cannot review the mail" in lab.errors(lab.save("other-thread"))
    assert lab.errors(lab.save()) == []


@pytest.mark.feature("progress-email-review-gate")
def test_changed_mail_cannot_use_the_helper_receipt(lab: MailLab) -> None:
    lab.hook()
    lab.mail.write_text(json.dumps({"subject": "changed", "html": "changed", "text": "changed"}))
    assert "the writer cannot review the mail" in lab.errors(lab.save())


@pytest.mark.feature("progress-email-review-gate")
def test_missing_helper_identity_retains_the_seat_rule(lab: MailLab) -> None:
    lab.hook("", session="writer-thread")
    assert "the writer cannot review the mail" in lab.errors(lab.save("writer-thread"))
    lab.monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "front-door")
    lab.hook("", session="front-thread")
    assert lab.errors(lab.save("front-thread")) == []


@pytest.mark.feature("progress-email-review-gate")
def test_another_seats_helper_can_save_its_review(lab: MailLab) -> None:
    lab.monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "front-door")
    lab.hook("front-child")
    review = lab.save("front-child")
    assert review["reviewer"] == "front-child"
    assert lab.errors(review) == []


@pytest.mark.feature("progress-email-review-gate")
def test_claude_helper_consumes_only_the_hook_issued_reference(lab: MailLab) -> None:
    lab.monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    lab.monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "writer-thread")
    patch = lab.hook("claude-child", session="writer-thread")
    assert patch is not None
    args = shlex.split(patch["command"])
    proof = args[args.index("--review-proof") + 1]
    review = lab.save("writer-thread", proof=proof)
    assert review["reviewer"] == "claude-child"
    assert lab.errors(review) == []
    assert "the writer cannot review the mail" in lab.errors(lab.save("writer-thread", proof=proof))


@pytest.mark.feature("progress-email-review-gate")
def test_claude_helper_reference_never_reads_as_an_option(lab: MailLab) -> None:
    lab.monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    lab.monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "writer-thread")
    lab.monkeypatch.setattr("secrets.token_bytes", lambda size: b"\xfb" * size)
    assert secrets.token_urlsafe(32).startswith("-")
    patch = lab.hook("claude-child", session="writer-thread")
    assert patch is not None
    review = lab.save("writer-thread", proof=shlex.split(patch["command"])[-1])
    assert review["reviewer"] == "claude-child"
    assert lab.errors(review) == []


@pytest.mark.feature("progress-email-review-gate")
def test_forged_receipt_reference_does_not_make_a_helper(lab: MailLab) -> None:
    assert "the writer cannot review the mail" in lab.errors(lab.save("writer-thread", proof="typed"))


@pytest.mark.feature("progress-email-review-gate")
def test_a_helper_that_holds_the_send_lock_cannot_review_itself(lab: MailLab) -> None:
    lab.monkeypatch.setenv("CODEX_THREAD_ID", "child")
    assert progress_email.main(["unlock", "repo"]) == 0
    assert progress_email.main(["lock", "repo"]) == 0
    lab.hook()
    assert "the writer cannot review the mail" in lab.errors(lab.save())


@pytest.mark.feature("progress-email-review-gate")
def test_fresh_check_plays_the_installed_command_without_sending_mail() -> None:
    from scripts.feature_checks.registered.progress_email_reading_session import check

    assert check()


@pytest.mark.feature("progress-email-review-gate")
def test_fresh_check_refuses_a_bridge_that_loses_the_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.registered.progress_email_reading_session import check

    monkeypatch.setattr(progress_email, "take_reading", lambda *args: {})
    assert not check()
