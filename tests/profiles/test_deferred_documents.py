from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_profile_render import _write
from tests.test_profile_render import world as world


@pytest.mark.feature("deferred-source-text-preserved")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_deferred_text_stays_whole_while_active_instructions_are_filtered(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    from scripts.profiles import doctrine, render

    _write(
        world["role"] / "profile.yml",
        "name: rb-role\nextends: [rb-base, rb-kit]\n"
        "disclosure:\n  start: [rule/bundle-rule]\n"
        "  demand: [rule/role-rule, profile/rb-base/preamble]\n",
    )
    monkeypatch.setattr(render.quarantine, "annotate", lambda text, source: "NOTICE\n" + text)
    monkeypatch.setattr(
        render.operator_rules,
        "lapsed",
        lambda bundle: SimpleNamespace(ids=("ended",), drop=lambda text: text.replace("MARKER", "FILTERED")),
    )
    home = getattr(render, f"render_{target}")("rb-role")
    assert home is not None
    original = {
        "rule/role-rule": "NOTICE\nROLE RULE MARKER\n",
        "profile/rb-base/preamble": "BASE PERSONA MARKER\n",
    }
    for identifier, text in original.items():
        assert doctrine.read(home, identifier) == text
    persona = (home / ("CLAUDE.md" if target == "claude" else "AGENTS.md")).read_text()
    assert "NOTICE\nBUNDLE RULE FILTERED" in persona
    assert "BUNDLE RULE MARKER" not in persona
    plan = render.native_plan(render._chain("rb-role"), home)
    assert plan is not None
    for identifier, text in original.items():
        assert next(doc.text for doc in plan.docs if doc.id == identifier) == text
