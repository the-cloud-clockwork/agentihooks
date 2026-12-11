from typing import Any

NOTE: dict[str, Any] = {"text": "a note", "retired": {"by": "cap", "reason": "stale", "at": 5}}
MEMORY: Any = None

# ruleid: feature-learned-note-restore
NOTE.pop("retired")

# ruleid: feature-learned-note-restore
NOTE.pop("retired", None)

# ruleid: feature-learned-note-restore
del NOTE["retired"]

# ok: feature-learned-note-restore
MEMORY.restore("eng-1@sw", 1, "master", "unrelated to learned note 3", 9, NOTE["retired"])

# ok: feature-learned-note-restore
kept = {name: value for name, value in NOTE.items() if name != "retired"}

# ok: feature-learned-note-restore
NOTE.pop("warrant", None)
