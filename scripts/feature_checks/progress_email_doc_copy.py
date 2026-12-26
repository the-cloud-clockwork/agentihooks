"""Live check that the loaded email skill builds its report from the copy of the doc a master on another computer saved,
played over a made up doc and a made up store."""

import json
import os
import subprocess
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any, cast
from unittest.mock import Mock, patch

REPO, WORDS = "probe", "words of the doc"
ITEM: dict[str, Any] = {"paragraph": {"bullet": {}, "elements": [{"textRun": {"content": WORDS}}]}}
DOC: dict[str, Any] = {"tabs": [{"documentTab": {"body": {"content": [ITEM]}}}]}


def holds() -> bool:
    """Whether a master with the Google sign in saves the doc without printing a word of it, and a sender without that
    sign in counts its items from the copy, naming the copy's time only once it is old."""
    from scripts.events.bus import StateEntry
    from scripts.feature_checks import progress_email_store
    from scripts.swarm import fresh_checks, progress_email

    collect = cast(Any, fresh_checks)._progress_email_collect()
    if collect is None:
        return False
    stores: dict[str, dict[str, StateEntry]] = {}
    signed_in = True

    def states(_: Any, bucket: str) -> Mock:
        kept = stores.setdefault(bucket, {})

        def write(key: str, value: bytes, revision: int = 0) -> int:
            kept[key] = StateEntry(key, value, revision + 1)
            return revision + 1

        return Mock(get=kept.get, create=write, update=write)

    def run(argv: list[str], **given: Any) -> subprocess.CompletedProcess[str]:
        if argv[0] != "gws":
            return cast(Any, progress_email_store)._command(argv, **given)
        if signed_in:
            return subprocess.CompletedProcess(argv, 0, json.dumps(DOC), "")
        return subprocess.CompletedProcess(argv, 2, "", "no credentials")

    def played(*argv: str) -> str:
        printed = StringIO()
        with redirect_stdout(printed):
            collect.main([*argv])
        return printed.getvalue()

    with (
        patch.dict(os.environ),
        patch.object(progress_email, "AtomicStateStore", states),
        patch.object(progress_email.swarm_store, "connect", Mock()),
        patch.multiple(
            collect,
            subprocess=Mock(run=run),
            owner_repo=Mock(return_value="probe/probe"),
            doc_changes=Mock(return_value=([], 0)),
        ),
        patch.multiple(collect._state, subprocess=Mock(run=run), repo_name_from_cwd=Mock(return_value=REPO)),
    ):
        os.environ.pop("AGENTIHOOKS_SWARM", None)
        try:
            saved = played("--save")
            signed_in = False
            fresh = json.loads(played())
            later = datetime.now(UTC) + timedelta(hours=2)
            old = json.loads(played("--now", later.strftime("%Y-%m-%dT%H:%M:%SZ")))
        except SystemExit:
            return False
    counted = [report["doc"]["total"] for report in (fresh, old)] == [1, 1]
    return WORDS not in saved and counted and fresh["doc_read_at"] is None and bool(old["doc_read_at"])
