"""Live check that a session gets a standing brain text once, again when it changed or a compaction removed it, asked of
the installed hook over a feed and a delivery record of its own."""

import contextlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SESSION, CHANNEL = "probe-broadcast-held", "brain"
FIRST, SECOND = "[Probe]\nfirst text", "[Probe]\nsecond text"


def sent_once() -> bool:
    """Whether the same text goes out once although it is republished, changed text goes out, the text goes out once more
    after a compaction, and a critical message keeps its repeat."""
    from hooks.context import broadcast

    def publish(text: str, severity: str = "warning") -> None:
        broadcast.clear_broadcasts(channel=CHANNEL)
        entry = {"message": text, "severity": severity, "persistent": True, "origin": {"id": "probe"}}
        broadcast.reconcile_channel_broadcasts(CHANNEL, [entry])  # pyright: ignore[reportUnknownMemberType]

    def channels(session_id: str) -> list[str]:
        return [CHANNEL] if session_id == SESSION else []

    def said(text: str) -> bool:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            broadcast.check_and_inject_broadcasts(SESSION)
        return text.splitlines()[1] in out.getvalue()

    with (
        TemporaryDirectory() as folder,
        patch.object(broadcast, "_broadcast_path", lambda: Path(folder) / "feed.json"),
        patch.object(broadcast, "_delivery_state_path", lambda: Path(folder) / "told.json"),
        patch.object(broadcast, "_get_session_channels", channels),
        patch.multiple(
            broadcast,
            BROADCAST_ENABLED=True,
            BROADCAST_MIN_INTERVAL_SEC=0,
            BROADCAST_DEDUP_BY_HASH=True,
            BROADCAST_PERSISTENT_THROTTLE=True,
        ),
        patch("hooks.context.worker_mode.active", lambda: False),
        patch("hooks.targets.buffers_single_envelope", lambda: False),
        patch("hooks.targets.emitter._forced", False),
        patch("hooks.targets.emitter._buffer", []),
    ):
        publish(FIRST)
        first = said(FIRST)
        publish(FIRST)
        again = said(FIRST)
        publish(SECOND)
        changed = said(SECOND) and not said(SECOND)
        broadcast.forget_told(SESSION)
        compacted = said(SECOND) and not said(SECOND)
        publish(FIRST, "critical")
        critical = said(FIRST) and said(FIRST)
    return first and not again and changed and compacted and critical
