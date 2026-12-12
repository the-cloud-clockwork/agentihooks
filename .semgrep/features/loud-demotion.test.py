from typing import Any

NUMBER = 2
INCOMING: dict[str, Any] = {"occupant": "engineer@a1b2c3-0001", "at": 5}

# ruleid: feature-loud-demotion
silent = {"by": INCOMING["occupant"], "reason": f"superseded by learned note {NUMBER}", "at": INCOMING["at"]}

# ok: feature-loud-demotion
loud = {"by": INCOMING["occupant"], "reason": f"superseded by learned note {NUMBER}", "at": 5, "successor": NUMBER}

# ruleid: feature-loud-demotion
plain = {"by": "operator", "reason": "superseded by learned note 2", "at": 5}

# ok: feature-loud-demotion
named = {"by": "operator", "reason": "superseded by learned note 2", "at": 5, "successor": 2}

# ok: feature-loud-demotion
stale = {"by": "operator", "reason": "stale", "at": 5}
