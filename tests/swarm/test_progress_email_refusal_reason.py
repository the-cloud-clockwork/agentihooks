import json
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import progress_email as mail


@pytest.mark.feature("progress-email-refusal-reason")
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("mail", "the rendered mail is incomplete"),
        ("repo", "the report names another repository"),
        ("copy", "the report does not name the saved document"),
        ("doc_at", "the report does not name the saved document"),
        ("left_at", "the report does not name the remaining work timestamp"),
    ],
)
def test_send_prints_the_input_refusal_reason_without_transport(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fault: str,
    reason: str,
) -> None:
    document = {
        "body": {
            "content": [
                {
                    "paragraph": {
                        "paragraphStyle": {"namedStyleType": "HEADING_1"},
                        "elements": [{"textRun": {"content": "What is left updated 1970-01-01T00:16:40Z"}}],
                    }
                }
            ]
        }
    }
    copy = {"saved_at": 1000, "document": document}
    rendered = {"subject": "Progress", "html": "<p>Progress</p>", "text": "Progress"}
    report: dict[str, Any] = {"repo": "agentihooks", "doc_at": 1000, "left_at": 1000}
    if fault == "mail":
        rendered["subject"] = ""
    elif fault == "repo":
        report["repo"] = "other"
    elif fault in ("doc_at", "left_at"):
        report[fault] = 999
    message, source = tmp_path / "mail.json", tmp_path / "report.json"
    message.write_text(json.dumps(rendered))
    source.write_text(json.dumps(report))
    monkeypatch.setattr(mail.swarm_store, "connect", lambda: object())
    monkeypatch.setattr(mail, "server_now", lambda store: 1000)
    monkeypatch.setattr(mail, "newest_copy", lambda *args: None if fault == "copy" else copy)

    def transport(*args: object) -> None:
        pytest.fail("a refused mail must not reach transport")

    monkeypatch.setattr(mail, "send_file", transport)
    assert mail.main(["send", "agentihooks", "--mail", str(message), "--report", str(source)]) == 1
    assert capsys.readouterr().out.strip() == f"refused: {reason}"
