"""Live check that the progress email of the loaded bundle is sent when only a picture link of its doc was renewed, that
another change is refused by its name, and that the installed command prints why it refuses a mail. Nothing is sent."""

import io
import json
import sys
from contextlib import redirect_stdout
from importlib import util
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from scripts.feature_checks.loaded_modules import lent

FOLDER = "profiles/master/.claude/skills/swarm-progress-notification-email/scripts"
REPO = "probe"


def _document(link: str = "first", text: str = "kept") -> dict[str, Any]:
    return {"revisionId": "r1", "inlineObjects": {"one": {"contentUri": link}}, "body": {"text": text}}


def _script() -> Any:
    """The send script of the loaded bundle, None when no loaded bundle has one."""
    from hooks.context import profile_chain

    roots = profile_chain.bundle_roots(cast(Any, profile_chain).read_state())
    file = next((path for _, root in roots if (path := root / FOLDER / "send.py").is_file()), None)
    spec = util.spec_from_file_location("progress_email_send", file) if file else None
    if file is None or spec is None or spec.loader is None:
        return None
    send = util.module_from_spec(spec)
    with patch.object(sys, "path", [str(file.parent), *sys.path]), lent({}):
        for name in ("_state", "collect"):
            sys.modules.pop(name, None)
        spec.loader.exec_module(send)
    return send


def _sent(send: Any, report: Path, live: dict[str, Any]) -> str:
    """What the script says of a mail whose saved doc now reads as this live one."""
    answers = {"clock": "0", "doc": json.dumps({"saved_at": 0, "document": _document()}), "send": "recorded"}

    def command(action: str, *_: str) -> str:
        return answers[action]

    def read_doc(_: str) -> dict[str, Any]:
        return live

    def left_items(*_: Any) -> list[str]:
        return []

    said = io.StringIO()
    with (
        patch.object(send._state, "command", command),
        patch.multiple(send.collect, read_doc=read_doc, left_items=left_items, DOC_ID="", FRESH_COPY_S=1),
        redirect_stdout(said),
    ):
        try:
            send.main([str(report), "--mail", "mail"])
        except SystemExit as refused:
            return str(refused)
    return said.getvalue().strip()


def _refused(folder: Path) -> str:
    """What the installed command prints for a mail that is no rendered mail."""
    from scripts.swarm import progress_email, store

    mail = folder / "mail.json"
    mail.write_text("[]")
    said = io.StringIO()
    with (
        patch.object(store, "connect", return_value=None),
        patch.object(progress_email, "server_now", return_value=0.0),
        redirect_stdout(said),
    ):
        progress_email.main(["send", REPO, "--mail", str(mail), "--report", str(mail)])
    return said.getvalue()


def named() -> bool:
    """Whether a renewed link sends, a changed text is named, and the command prints the reason of its refusal."""
    send = _script()
    if send is None:
        return False
    with TemporaryDirectory() as folder:
        report = Path(folder) / "report.json"
        report.write_text(json.dumps({"repo": REPO}))
        return (
            _sent(send, report, _document(link="second")) == "recorded"
            and "document.body.text" in _sent(send, report, _document(text="changed"))
            and "the rendered mail is incomplete" in _refused(Path(folder))
        )
